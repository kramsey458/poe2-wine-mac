// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once

// A pixel shader that writes its own depth runs in full for every pixel, also
// where the depth test then drops the result. The GPU learns the depth too late.
// So such a shader gets a front block. It computes only the depth, reads the
// depth buffer as it was before the pass, and discards a pixel that is clearly
// behind it. The depth test would have dropped exactly these pixels anyway.
//
// The block computes the depth a second time, and Metal may round that in
// another way. So it compares with a margin that no rounding reaches, and leaves
// everything close to the depth test. The shader itself stays as it is.
//
// The driver binds one 64-bit number for the whole pass: the depth buffer, or 0.
// With 0 the front block does nothing. The driver binds the depth buffer only in
// a pass that loads it and in which no draw writes depth.
// Included by dxbc_converter.cpp only.

#include "llvm/ADT/DenseMap.h"
#include "llvm/ADT/SetVector.h"
#include "llvm/Analysis/ValueTracking.h"
#include "llvm/IR/Constants.h"
#include "llvm/IR/DerivedTypes.h"
#include "llvm/IR/IRBuilder.h"
#include "llvm/IR/Instructions.h"
#include "llvm/IR/IntrinsicInst.h"
#include "llvm/IR/Metadata.h"
#include "llvm/IR/Module.h"
#include "llvm/IR/Operator.h"

namespace llvm::air {

namespace depth_first {

// With 0 far away the depth of most things is a small number, so there the margin is a share of the depth, with a floor for the
// numbers next to 0. With 1 far away it is fixed. The driver binds no 16-bit depth, whose steps are larger than the floor.
constexpr double kShare = 1. / (1 << 9), kFloor = 1. / (1 << 20), kFixed = 1. / (1 << 14);
constexpr unsigned kMostParts = 320, kMostReads = 2;

struct Shader {
  Function *function = nullptr;
  Argument *position = nullptr, *target = nullptr;
  int depth = -1; // its place in the result
  const char *refusal = nullptr;

  Shader(Module &m, unsigned slot) {
    auto *node = m.getNamedMetadata("air.fragment");
    if (!node || node->getNumOperands() != 1 || node->getOperand(0)->getNumOperands() < 3)
      return;
    auto *entry = node->getOperand(0);
    auto *value = dyn_cast_or_null<ValueAsMetadata>(entry->getOperand(0));
    auto *outputs = dyn_cast_or_null<MDNode>(entry->getOperand(1)), *inputs = dyn_cast_or_null<MDNode>(entry->getOperand(2));
    auto *f = value ? dyn_cast<Function>(value->getValue()) : nullptr;
    if (!f || f->isDeclaration() || !outputs || !inputs)
      return;
    auto text = [](const MDNode *n, unsigned i) {
      auto *s = i < n->getNumOperands() ? dyn_cast_or_null<MDString>(n->getOperand(i)) : nullptr;
      return s ? s->getString() : StringRef();
    };
    auto number = [](const MDNode *n, unsigned i) {
      auto *c = i < n->getNumOperands() ? mdconst::dyn_extract_or_null<ConstantInt>(n->getOperand(i)) : nullptr;
      return c ? c->getZExtValue() : ~0ull;
    };
    for (unsigned i = 0; i < outputs->getNumOperands(); ++i)
      if (auto *n = dyn_cast<MDNode>(outputs->getOperand(i)); n && text(n, 0) == "air.depth")
        depth = i;
    for (auto &item : inputs->operands()) {
      auto *n = dyn_cast<MDNode>(item);
      if (!n || number(n, 0) >= f->arg_size())
        continue;
      auto *argument = f->getArg(number(n, 0));
      if (text(n, 1) == "air.position")
        position = argument;
      if (text(n, 1) == "air.buffer")
        for (unsigned i = 2; i + 1 < n->getNumOperands(); ++i)
          if (text(n, i) == "air.location_index" && number(n, i + 1) == slot)
            target = argument;
    }
    function = f;
  }
};

// What the depth is made of, operands first. Empty if it needs more than plain arithmetic and a few reads.
// A value that the result needs without a phi runs for every pixel that reaches the end, so it can run early.
SetVector<Instruction *>
partsOf(Shader &s, Value *&depth) {
  auto no = [&](const char *why) { s.refusal = why; return SetVector<Instruction *>(); };
  ReturnInst *ret = nullptr;
  for (auto &block : *s.function) {
    if (auto *r = dyn_cast<ReturnInst>(block.getTerminator())) {
      if (isa_and_nonnull<Constant>(r->getReturnValue()))
        continue; // Patch 33 leaves with a constant once a whole quad is lost.
      if (ret)
        return no("returns");
      ret = r;
    }
    for (auto &i : block) {
      if (auto *store = dyn_cast<StoreInst>(&i)) {
        if (!store->isSimple() || !isa<AllocaInst>(getUnderlyingObject(store->getPointerOperand())))
          return no("write");
      } else if (auto *call = dyn_cast<CallInst>(&i)) {
        auto *callee = call->getCalledFunction();
        if (!callee || !callee->isDeclaration())
          return no("call");
        auto name = callee->getName();
        if (name != "air.discard_fragment" && !name.startswith("air.dfdx.") && !name.startswith("air.dfdy.") &&
            !call->onlyReadsMemory() && !callee->isIntrinsic())
          return no("effect");
      } else if (i.isAtomic()) {
        return no("atomic");
      }
    }
  }
  if (!ret || !ret->getReturnValue())
    return no("result");
  for (auto *in = dyn_cast<InsertValueInst>(ret->getReturnValue()); in && !depth; in = dyn_cast<InsertValueInst>(in->getAggregateOperand()))
    if (in->getNumIndices() == 1 && in->getIndices()[0] == unsigned(s.depth))
      depth = in->getInsertedValueOperand();
  if (!depth || !depth->getType()->isFloatTy() || !isa<Instruction>(depth))
    return no("depth");

  auto plain = [](Instruction *i) {
    return isa<BinaryOperator>(i) || isa<UnaryOperator>(i) || isa<CmpInst>(i) || isa<SelectInst>(i) || isa<CastInst>(i) ||
           isa<GetElementPtrInst>(i) || isa<ExtractElementInst>(i) || isa<InsertElementInst>(i) || isa<ShuffleVectorInst>(i) ||
           isa<ExtractValueInst>(i) || isa<InsertValueInst>(i) || isa<FreezeInst>(i);
  };
  SetVector<Instruction *> parts;
  unsigned reads = 0;
  SmallVector<std::pair<Instruction *, unsigned>, 32> stack{{cast<Instruction>(depth), 0}};
  while (!stack.empty()) {
    auto [i, n] = stack.back();
    if (parts.count(i)) {
      stack.pop_back();
      continue;
    }
    if (!n) {
      if (parts.size() + stack.size() > kMostParts)
        return no("size");
      if (auto *load = dyn_cast<LoadInst>(i)) {
        if (!load->isSimple() || !load->getPointerAddressSpace())
          return no("local");
      } else if (auto *call = dyn_cast<CallInst>(i)) {
        auto name = call->getCalledFunction()->getName();
        if (name.startswith("air.dfd") || name.contains("quad") || name.contains("simd") || name.contains("discard") ||
            name.contains("helper") || (!call->doesNotAccessMemory() && !call->onlyReadsMemory()))
          return no("neighbors");
        if (!call->doesNotAccessMemory() && ++reads > kMostReads)
          return no("reads");
      } else if (!plain(i)) {
        return no("control flow");
      }
    }
    Instruction *next = nullptr;
    while (n < i->getNumOperands() && (!next || parts.count(next)))
      next = dyn_cast<Instruction>(i->getOperand(n++));
    stack.back().second = std::max(n, 1u);
    if (next && !parts.count(next)) {
      stack.push_back({next, 0});
      continue;
    }
    parts.insert(i);
    stack.pop_back();
  }
  return parts;
}

} // namespace depth_first

// Returns why the shader stays as it is, or null. nearer: a smaller depth is in front.
const char *
DepthFirst(Module &m, unsigned slot, bool nearer) {
  using namespace depth_first;
  Shader s(m, slot);
  if (!s.function || !s.position || !s.target || s.depth < 0)
    return "no depth";
  Value *depth = nullptr;
  const auto parts = partsOf(s, depth);
  if (parts.empty())
    return s.refusal;

  auto &c = m.getContext();
  auto &fn = *s.function;
  auto *body = &fn.getEntryBlock();
  SmallVector<AllocaInst *, 32> locals;
  for (auto &i : *body)
    if (auto *local = dyn_cast<AllocaInst>(&i))
      locals.push_back(local);
  auto *entry = BasicBlock::Create(c, "depth.entry", &fn, body), *front = BasicBlock::Create(c, "depth.first", &fn, body),
       *behind = BasicBlock::Create(c, "depth.behind", &fn, body);
  for (auto *local : locals)
    local->moveBefore(*entry, entry->end());

  auto *flt = Type::getFloatTy(c);
  auto *word = Type::getInt32Ty(c);
  auto number = [&](double x) { return ConstantFP::get(flt, x); };
  auto *opaque = StructType::getTypeByName(c, "struct._depth_2d_t");
  if (!opaque)
    opaque = StructType::create(c, "struct._depth_2d_t");
  auto *texture = opaque->getPointerTo(1);

  IRBuilder<> b(entry);
  auto *bound = b.CreateLoad(b.getInt64Ty(), b.CreateBitCast(s.target, b.getInt64Ty()->getPointerTo(s.target->getType()->getPointerAddressSpace())));
  b.CreateCondBr(b.CreateICmpNE(bound, b.getInt64(0)), front, body);

  // Frozen inputs keep a compiler from merging the copy with the shader's own arithmetic, which could change that.
  b.SetInsertPoint(front);
  DenseMap<Value *, Value *> copies;
  for (auto *part : parts) {
    auto *copy = part->clone();
    for (auto &use : copy->operands()) {
      auto &now = copies[use.get()];
      if (!now)
        now = isa<Argument>(use.get()) && !use->getType()->isPointerTy() ? b.CreateFreeze(use.get()) : use.get();
      use.set(now);
    }
    b.Insert(copy);
    if (isa<FPMathOperator>(copy)) {
      copy->setHasNoNaNs(false);
      copy->setHasNoInfs(false);
    }
    copy->dropUnknownNonDebugMetadata();
    copies[part] = isa<LoadInst>(copy) && !copy->getType()->isPointerTy() ? b.CreateFreeze(copy) : copy;
  }
  auto *ours = copies[depth];

  auto attribute = [&](unsigned at, Attribute::AttrKind kind) { return std::pair(at, Attribute::get(c, kind)); };
  auto attributes = AttributeList::get(c, {attribute(1, Attribute::NoCapture), attribute(1, Attribute::ReadOnly), attribute(~0u, Attribute::ArgMemOnly),
                                           attribute(~0u, Attribute::NoUnwind), attribute(~0u, Attribute::WillReturn), attribute(~0u, Attribute::ReadOnly)});
  auto *place = FixedVectorType::get(word, 2);
  auto read = m.getOrInsertFunction("air.read_depth_2d.f32",
                                    FunctionType::get(StructType::get(c, {flt, b.getInt8Ty()}), {texture, word, place, word, word}, false), attributes);
  auto *handle = b.CreateLoad(texture, b.CreateBitCast(s.target, texture->getPointerTo(s.target->getType()->getPointerAddressSpace())));
  auto *at = b.CreateFPToUI(b.CreateShuffleVector(s.position, ArrayRef<int>{0, 1}), place);
  auto *before = b.CreateFreeze(b.CreateExtractValue(b.CreateCall(read, {handle, b.getInt32(1), at, b.getInt32(0), b.getInt32(1)}), {0u}));

  // The written depth is clamped to 0..1, so a limit outside of that proves nothing. A NaN fails every comparison and stays.
  auto *limit = nearer ? b.CreateFAdd(before, number(kFixed)) : b.CreateFSub(b.CreateFMul(before, number(1 - kShare)), number(kFloor));
  auto *hidden = nearer ? b.CreateAnd(b.CreateFCmpOGT(ours, limit), b.CreateFCmpOLT(limit, number(1)))
                        : b.CreateAnd(b.CreateFCmpOLT(ours, limit), b.CreateFCmpOGT(limit, number(0)));
  b.CreateCondBr(b.CreateFreeze(hidden), behind, body);

  b.SetInsertPoint(behind);
  b.CreateCall(m.getOrInsertFunction("air.discard_fragment", b.getVoidTy()));
  b.CreateBr(body);
  return nullptr;
}

} // namespace llvm::air
