// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once

// Counts what becomes of the pixels of a shader: how many enter it, and how many
// each of its tests drops. For measurements only, in a second version of a pixel
// shader that a few frames use.
//
// Writing to memory switches off Metal's early depth test. So this works only
// where that changes nothing: for a shader that writes its own depth, because its
// depth is not known before it ends, or with the early test demanded by name. The
// caller may demand it if the pipeline writes neither depth nor stencil. Metal
// then tests early without the counter too, and the picture is the same.
// Included by dxbc_converter.cpp only.

#include "narrow_varyings.hpp"
#include "llvm/ADT/SmallPtrSet.h"
#include "llvm/Analysis/VectorUtils.h"
#include "llvm/IR/InstIterator.h"

namespace llvm::air {

// The order of the four numbers in memory.
enum : unsigned { kPixelsEntered, kPixelsScene, kPixelsAlpha, kPixelsOther };
constexpr unsigned kPixelCountSlot = 30; // D3D12 pipelines bind nothing above 7.

inline SmallVector<Instruction *, 4>
FindDiscards(Function &fn) {
  SmallVector<Instruction *, 4> found;
  for (auto &i : instructions(fn))
    if (auto *call = dyn_cast<CallInst>(&i))
      if (auto *callee = call->getCalledFunction(); callee && callee->getName() == "air.discard_fragment")
        found.push_back(call);
  return found;
}

namespace {

// Everything a value is computed from.
void
addSources(Value *from, SmallPtrSetImpl<const Value *> &seen) {
  SmallVector<Value *, 32> work{from};
  while (!work.empty()) {
    auto *at = dyn_cast<Instruction>(work.pop_back_val());
    if (!at || !seen.insert(at).second)
      continue;
    work.append(at->op_begin(), at->op_end());
    // Constants that meet here only say which way the shader went.
    auto *phi = dyn_cast<PHINode>(at);
    if (phi && all_of(phi->incoming_values(), [](Value *v) { return isa<Constant>(v); }))
      for (auto *block : phi->blocks())
        if (auto *branch = dyn_cast<BranchInst>(block->getTerminator()); branch && branch->isConditional())
          work.push_back(branch->getCondition());
  }
}

} // namespace

// Known holds the discards of the shader itself. Any other was added by a pass
// that drops pixels without color, so it is a test of alpha. A shader's own test
// is one of alpha if it depends on the alpha that is returned. Otherwise it is
// the test against the scene if it reads a texture.
// False if a counter would change which pixels enter.
inline bool
CountPixels(Module &m, ArrayRef<Instruction *> known, bool early) {
  Stage stage(m, "air.fragment");
  if (!stage.function)
    return false;
  auto *entry = stage.node->getOperand(0);
  bool depth = false;
  for (auto &item : stage.outputs->operands()) {
    auto *record = dyn_cast_or_null<MDNode>(item);
    if (!record || record->getNumOperands() == 0)
      return false;
    if (text(record->getOperand(0)) != "air.depth")
      continue;
    depth = any_of(record->operands(), [](const MDOperand &op) { return text(op) == "air.any"; });
    if (!depth)
      return false; // A promise about the depth lets Metal test early.
  }
  if (depth == early || entry->getNumOperands() != 3)
    return false;
  for (auto &item : stage.inputs->operands()) {
    auto *record = dyn_cast_or_null<MDNode>(item);
    for (unsigned i = 0; record && i + 1 < record->getNumOperands(); ++i)
      if (text(record->getOperand(i)) == "air.location_index" && text(record->getOperand(1)) == "air.buffer" &&
          mdconst::extract<ConstantInt>(record->getOperand(i + 1))->getZExtValue() == kPixelCountSlot)
        return false;
  }

  auto &c = m.getContext();
  auto *old = stage.function;
  Type *number = Type::getInt32Ty(c), *place = number->getPointerTo(1);
  SmallVector<Type *, 64> types(old->getFunctionType()->param_begin(), old->getFunctionType()->param_end());
  types.push_back(place);
  auto *made = replaceFunction(*old, FunctionType::get(old->getReturnType(), types, false));
  for (unsigned i = 0; i < old->arg_size(); ++i) {
    made->getArg(i)->takeName(old->getArg(i));
    old->getArg(i)->replaceAllUsesWith(made->getArg(i));
  }
  for (auto kind : {Attribute::ReadNone, Attribute::ReadOnly, Attribute::ArgMemOnly, Attribute::NoSync})
    made->removeFnAttr(kind);
  auto *counts = made->getArg(old->arg_size());

  auto name = [&](StringRef s) -> Metadata * { return MDString::get(c, s); };
  auto value = [&](unsigned n) -> Metadata * { return ConstantAsMetadata::get(ConstantInt::get(number, n)); };
  SmallVector<Metadata *, 64> inputs(stage.inputs->op_begin(), stage.inputs->op_end());
  inputs.push_back(MDNode::get(c, {value(old->arg_size()), name("air.buffer"), name("air.location_index"),
                                   value(kPixelCountSlot), value(1), name("air.read_write"), name("air.address_space"),
                                   value(1), name("air.arg_type_size"), value(4), name("air.arg_type_align_size"),
                                   value(4), name("air.arg_type_name"), name("uint"), name("air.arg_name"),
                                   name("pixel_counts")}));
  stage.replace(made, stage.outputs, MDNode::get(c, inputs));
  if (early) {
    auto *now = stage.node->getOperand(0);
    SmallVector<Metadata *, 4> fields(now->op_begin(), now->op_end());
    fields.push_back(name("early_fragment_tests"));
    stage.node->setOperand(0, MDNode::get(c, fields));
  }

  SmallPtrSet<const Value *, 8> alphas;
  for (auto &block : *made) {
    auto *ret = dyn_cast<ReturnInst>(block.getTerminator());
    auto *type = ret && ret->getReturnValue() ? dyn_cast<StructType>(ret->getReturnValue()->getType()) : nullptr;
    for (unsigned i = 0; type && i < type->getNumElements(); ++i) {
      auto *color = dyn_cast<FixedVectorType>(type->getElementType(i));
      auto *field = color && color->getNumElements() == 4 ? FindInsertedValue(ret->getReturnValue(), {i}) : nullptr;
      if (auto *alpha = field ? findScalarElement(field, 3) : nullptr; alpha && isa<Instruction>(alpha))
        alphas.insert(alpha);
    }
  }
  auto kind = [&](Instruction *discard) {
    if (!is_contained(known, discard))
      return kPixelsAlpha;
    SmallPtrSet<const Value *, 32> sources;
    for (auto *before : predecessors(discard->getParent()))
      if (auto *branch = dyn_cast<BranchInst>(before->getTerminator()); branch && branch->isConditional())
        addSources(branch->getCondition(), sources);
    if (any_of(alphas, [&](const Value *a) { return sources.count(a); }))
      return kPixelsAlpha;
    return any_of(sources, [](const Value *v) {
      auto *call = dyn_cast<CallInst>(v);
      auto *callee = call ? call->getCalledFunction() : nullptr;
      const auto name = callee ? callee->getName() : StringRef();
      return name.startswith("air.sample_") || name.startswith("air.gather_") ||
             (name.startswith("air.read_") && !name.contains("_buffer_"));
    }) ? kPixelsScene : kPixelsOther;
  };

  auto *flag = Type::getInt1Ty(c);
  auto add = m.getOrInsertFunction("air.atomic.global.add.u.i32",
                                   FunctionType::get(number, {place, number, number, number, flag}, false));
  if (auto *f = dyn_cast<Function>(add.getCallee())) {
    f->addParamAttr(0, Attribute::NoCapture);
    f->addFnAttr(Attribute::NoUnwind);
    f->addFnAttr(Attribute::WillReturn);
  }
  auto count = [&](IRBuilder<> &b, unsigned which, Value *much) {
    b.CreateCall(add, {b.CreateConstInBoundsGEP1_32(number, counts, which), much, b.getInt32(0), b.getInt32(3), b.getTrue()});
  };
  // A pixel goes on after its first discard and may meet a second one.
  IRBuilder<> b(&*made->getEntryBlock().begin());
  auto *alive = b.CreateAlloca(number);
  b.CreateStore(b.getInt32(1), alive);
  count(b, kPixelsEntered, b.getInt32(1));
  for (auto *at : FindDiscards(*made)) {
    const unsigned which = kind(at);
    b.SetInsertPoint(at);
    count(b, which, b.CreateLoad(number, alive));
    b.CreateStore(b.getInt32(0), alive);
  }
  return true;
}

} // namespace llvm::air
