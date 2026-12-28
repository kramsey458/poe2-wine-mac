// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once

// Metal drops a vertex output that the pixel shader never reads, but it keeps
// all four numbers of one that is read in part. So a vertex shader offers each
// output in every selection of its numbers: x, y, xy, z and so on. A pixel
// shader takes the one selection it needs, and Metal drops the others for free.
// Which shaders are combined does not matter, so each needs only this one form.
//
// A pixel shader keeps the number and order of its inputs and as many steps to
// each number, so that its arithmetic is compiled as before. In the vertex
// shader Metal may round an output differently once its neighbors are gone. So a
// selection still depends on them, through a condition that never comes true.
// Included by dxbc_converter.cpp only.

#include "llvm/ADT/STLExtras.h"
#include "llvm/Analysis/ValueTracking.h"
#include "llvm/IR/Constants.h"
#include "llvm/IR/DerivedTypes.h"
#include "llvm/IR/IRBuilder.h"
#include "llvm/IR/Instructions.h"
#include "llvm/IR/Metadata.h"
#include "llvm/IR/Module.h"
#include "llvm/Transforms/Utils/Local.h"
#include <bitset>
#include <string>

namespace llvm::air {

namespace {

constexpr unsigned kWhole = 15;

StringRef
text(const MDOperand &op) {
  auto *s = dyn_cast_or_null<MDString>(op);
  return s ? s->getString() : StringRef();
}

unsigned
numbers(unsigned mask) {
  return std::bitset<4>(mask).count();
}

Type *
narrowType(Type *whole, unsigned mask) {
  auto *element = cast<VectorType>(whole)->getElementType();
  return numbers(mask) == 1 ? element : FixedVectorType::get(element, numbers(mask));
}

// The record of a selection: user(NAME0) of float4 becomes user(NAME0_xz) of float2.
MDNode *
narrowRecord(const MDNode *whole, unsigned mask) {
  auto &c = whole->getContext();
  std::string suffix = "_";
  for (unsigned lane = 0; lane < 4; ++lane)
    if (mask >> lane & 1)
      suffix += "xyzw"[lane];
  SmallVector<Metadata *, 12> out;
  for (unsigned i = 0; i < whole->getNumOperands(); ++i) {
    Metadata *item = whole->getOperand(i);
    StringRef now = text(whole->getOperand(i)), before = i ? text(whole->getOperand(i - 1)) : StringRef();
    if (now.startswith("user(") && now.endswith(")"))
      item = MDString::get(c, (now.drop_back() + suffix + ")").str());
    else if (before == "air.arg_type_name")
      item = MDString::get(c, (now.drop_back() + (numbers(mask) == 1 ? "" : std::to_string(numbers(mask)))).str());
    else if (before == "air.arg_name")
      item = MDString::get(c, (now + suffix).str());
    out.push_back(item);
  }
  return MDNode::get(c, out);
}

// A user-defined value of four 32-bit numbers (Metal's float4, int4 or uint4).
// Metal interpolates a single half in another way than a half4, so those stay whole.
bool
isWhole(const MDNode *n, StringRef kind, Type *type) {
  auto *v = dyn_cast<FixedVectorType>(type);
  if (!n || !v || v->getNumElements() != 4 || v->getScalarSizeInBits() != 32)
    return false;
  bool right = false, four = false, user = false;
  for (unsigned i = 0; i < n->getNumOperands(); ++i) {
    StringRef now = text(n->getOperand(i));
    right |= i < 2 && now == kind;
    user |= now.startswith("user(") && now.endswith(")");
    four |= i && text(n->getOperand(i - 1)) == "air.arg_type_name" && now.endswith("4");
  }
  return right && four && user;
}

Function *
replaceFunction(Function &old, FunctionType *type) {
  auto *made = Function::Create(type, old.getLinkage(), old.getAddressSpace(), "", old.getParent());
  made->takeName(&old);
  made->setCallingConv(old.getCallingConv());
  made->setUnnamedAddr(old.getUnnamedAddr());
  SmallVector<AttributeSet, 32> attributes;
  for (unsigned i = 0; i < old.arg_size(); ++i)
    attributes.push_back(old.getAttributes().getParamAttrs(i));
  made->setAttributes(AttributeList::get(old.getContext(), old.getAttributes().getFnAttrs(), {}, attributes));
  made->getBasicBlockList().splice(made->begin(), old.getBasicBlockList());
  return made;
}

struct Stage {
  NamedMDNode *node = nullptr;
  Function *function = nullptr;
  MDNode *outputs = nullptr, *inputs = nullptr;
  Stage(Module &m, StringRef name) {
    node = m.getNamedMetadata(name);
    if (!node || node->getNumOperands() != 1 || node->getOperand(0)->getNumOperands() < 3)
      return;
    auto *entry = node->getOperand(0);
    auto *value = dyn_cast_or_null<ValueAsMetadata>(entry->getOperand(0));
    outputs = dyn_cast_or_null<MDNode>(entry->getOperand(1));
    inputs = dyn_cast_or_null<MDNode>(entry->getOperand(2));
    if (value && outputs && inputs)
      function = dyn_cast<Function>(value->getValue());
  }
  void replace(Function *made, MDNode *new_outputs, MDNode *new_inputs) {
    auto *old = node->getOperand(0);
    SmallVector<Metadata *, 4> out(old->op_begin(), old->op_end());
    out[0] = ValueAsMetadata::get(made);
    out[1] = new_outputs;
    out[2] = new_inputs;
    node->setOperand(0, MDNode::get(made->getContext(), out));
    function->eraseFromParent();
  }
};

bool
offerSelections(Module &m) {
  Stage stage(m, "air.vertex");
  if (!stage.function)
    return false;
  auto &c = m.getContext();
  auto *type = dyn_cast<StructType>(stage.function->getReturnType());
  if (!type || type->getNumElements() != stage.outputs->getNumOperands())
    return false;

  // The usual outputs stay where they are, the selections follow.
  struct Item { unsigned field, mask; };
  SmallVector<Item, 256> items;
  SmallVector<Type *, 256> types(type->element_begin(), type->element_end());
  SmallVector<Metadata *, 256> records(stage.outputs->op_begin(), stage.outputs->op_end());
  for (unsigned i = 0; i < type->getNumElements(); ++i) {
    auto *record = dyn_cast<MDNode>(stage.outputs->getOperand(i));
    if (!isWhole(record, "air.vertex_output", type->getElementType(i)))
      continue;
    for (unsigned mask = 1; mask < kWhole; ++mask) {
      items.push_back({i, mask});
      types.push_back(narrowType(type->getElementType(i), mask));
      records.push_back(narrowRecord(record, mask));
    }
  }
  if (items.empty())
    return false;

  auto *result = StructType::get(c, types, type->isPacked());
  auto *old = stage.function;
  auto *made = replaceFunction(*old, FunctionType::get(result, old->getFunctionType()->params(), false));
  for (unsigned i = 0; i < old->arg_size(); ++i) {
    made->getArg(i)->takeName(old->getArg(i));
    old->getArg(i)->replaceAllUsesWith(made->getArg(i));
  }
  Argument *vertex = nullptr;
  for (auto &item : stage.inputs->operands()) {
    auto *record = dyn_cast<MDNode>(item);
    if (record && record->getNumOperands() > 1 && text(record->getOperand(1)) == "air.vertex_id")
      vertex = made->getArg(mdconst::extract<ConstantInt>(record->getOperand(0))->getZExtValue());
  }
  SmallVector<ReturnInst *, 2> returns;
  for (auto &block : *made)
    if (auto *ret = dyn_cast<ReturnInst>(block.getTerminator()))
      returns.push_back(ret);
  for (auto *ret : returns) {
    IRBuilder<> b(ret);
    auto *whole = ret->getReturnValue();
    Value *value = UndefValue::get(result);
    SmallVector<Value *, 32> fields;
    for (unsigned i = 0; i < type->getNumElements(); ++i) {
      Value *field = FindInsertedValue(whole, {i});
      fields.push_back(field ? field : b.CreateExtractValue(whole, {i}));
      value = b.CreateInsertValue(value, fields.back(), {i});
    }
    // All bits set for a vertex number that no draw reaches. Metal cannot know that.
    auto *never = vertex ? b.CreateSExt(b.CreateICmpEQ(vertex, b.getInt32(0x80000000u)), b.getInt32Ty()) : nullptr;
    for (unsigned i = 0; i < items.size(); ++i) {
      SmallVector<int, 4> lanes;
      for (int lane = 0; lane < 4; ++lane)
        if (items[i].mask >> lane & 1)
          lanes.push_back(lane);
      auto *field = fields[items[i].field];
      if (never) {
        Value *rest = nullptr;
        for (int lane = 0; lane < 4; ++lane)
          if (!(items[i].mask >> lane & 1)) {
            auto *bits = b.CreateBitCast(b.CreateExtractElement(field, b.getInt32(lane)), b.getInt32Ty());
            rest = rest ? b.CreateXor(rest, bits) : bits;
          }
        auto *first = b.CreateExtractElement(field, b.getInt32(lanes[0]));
        auto *kept = b.CreateXor(b.CreateBitCast(first, b.getInt32Ty()), b.CreateAnd(rest, never));
        field = b.CreateInsertElement(field, b.CreateBitCast(kept, first->getType()), b.getInt32(lanes[0]));
      }
      auto *part = lanes.size() == 1 ? b.CreateExtractElement(field, b.getInt32(lanes[0])) : b.CreateShuffleVector(field, lanes);
      value = b.CreateInsertValue(value, part, {type->getNumElements() + i});
    }
    b.CreateRet(value);
    ret->eraseFromParent();
    RecursivelyDeleteTriviallyDeadInstructions(whole);
  }
  stage.replace(made, MDNode::get(c, records), stage.inputs);
  return true;
}

// Which of four numbers are used. Anything but taking numbers out counts as all.
unsigned
readMask(const Value &vector) {
  unsigned mask = 0;
  for (auto *user : vector.users()) {
    if (auto *read = dyn_cast<ExtractElementInst>(user)) {
      auto *lane = dyn_cast<ConstantInt>(read->getIndexOperand());
      mask |= lane && lane->getZExtValue() < 4 ? 1u << lane->getZExtValue() : kWhole;
    } else if (auto *shuffle = dyn_cast<ShuffleVectorInst>(user); shuffle && isa<UndefValue>(shuffle->getOperand(1))) {
      unsigned used = 0;
      for (int lane : shuffle->getShuffleMask())
        if (lane >= 0 && lane < 4)
          used |= 1u << lane;
      if (!used)
        return kWhole;
      // A shuffle needs a vector, so take a second number along.
      mask |= numbers(used) == 1 ? used | (used == 8 ? 4 : used << 1) : used;
    } else if (isa<FreezeInst>(user)) {
      mask |= readMask(*user);
    } else {
      return kWhole;
    }
  }
  return mask;
}

// Read the selection wherever the whole vector was read, in as many steps as before.
void
readSelection(Value &whole, Value *selection, unsigned mask) {
  int place[4], count = 0;
  for (unsigned lane = 0; lane < 4; ++lane)
    place[lane] = mask >> lane & 1 ? count++ : -1;
  for (auto *user : make_early_inc_range(whole.users())) {
    auto *at = cast<Instruction>(user);
    IRBuilder<> b(at);
    if (auto *read = dyn_cast<ExtractElementInst>(user)) {
      int lane = place[cast<ConstantInt>(read->getIndexOperand())->getZExtValue()];
      read->replaceAllUsesWith(count == 1 ? selection : b.CreateExtractElement(selection, b.getInt32(lane)));
    } else if (auto *shuffle = dyn_cast<ShuffleVectorInst>(user)) {
      SmallVector<int, 4> lanes;
      for (int lane : shuffle->getShuffleMask())
        lanes.push_back(lane >= 0 && lane < 4 ? place[lane] : -1);
      shuffle->replaceAllUsesWith(b.CreateShuffleVector(selection, lanes));
    } else {
      readSelection(*user, b.CreateFreeze(selection), mask);
    }
    at->eraseFromParent();
  }
}

bool
takeSelections(Module &m) {
  Stage stage(m, "air.fragment");
  if (!stage.function)
    return false;
  auto &c = m.getContext();
  auto *old = stage.function;
  SmallVector<Type *, 64> types(old->getFunctionType()->param_begin(), old->getFunctionType()->param_end());
  SmallVector<Metadata *, 64> records(stage.inputs->op_begin(), stage.inputs->op_end());
  SmallVector<unsigned, 64> masks(old->arg_size(), kWhole);
  bool any = false;
  for (auto &item : records) {
    auto *record = dyn_cast<MDNode>(item);
    auto *at = record ? mdconst::dyn_extract_or_null<ConstantInt>(record->getOperand(0)) : nullptr;
    if (!at || at->getZExtValue() >= old->arg_size())
      return false;
    unsigned i = at->getZExtValue();
    // An input that is read at a chosen place is a pointer, so it stays whole.
    if (!isWhole(record, "air.fragment_input", types[i]))
      continue;
    unsigned mask = readMask(*old->getArg(i));
    if (!mask || mask == kWhole)
      continue;
    masks[i] = mask;
    types[i] = narrowType(types[i], mask);
    item = narrowRecord(record, mask);
    any = true;
  }
  if (!any)
    return false;

  auto *made = replaceFunction(*old, FunctionType::get(old->getReturnType(), types, false));
  for (unsigned i = 0; i < old->arg_size(); ++i) {
    auto *from = old->getArg(i), *to = made->getArg(i);
    to->takeName(from);
    if (masks[i] == kWhole) {
      from->replaceAllUsesWith(to);
      continue;
    }
    IRBuilder<> b(&*made->getEntryBlock().getFirstInsertionPt());
    // Taking a number out of a vector is one step more than using it directly. Keep that step.
    Value *selection = numbers(masks[i]) == 1 ? b.CreateFreeze(to) : static_cast<Value *>(to);
    readSelection(*from, selection, masks[i]);
  }
  stage.replace(made, stage.outputs, MDNode::get(c, records));
  return true;
}

} // namespace

// False if the module has nothing to hand over or to select.
inline bool
NarrowVaryings(Module &M) {
  return offerSelections(M) || takeSelections(M);
}

} // namespace llvm::air
