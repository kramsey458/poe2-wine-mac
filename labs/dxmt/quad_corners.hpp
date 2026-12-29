// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once

// Some vertex shaders build quads from the vertex number alone: number / 6 is
// the quad and number % 6 the corner of its two triangles. A draw without
// indices runs them six times per quad, although two corners usually repeat.
// If corner 4 gives what corner 2 gives, and 5 what 1 gives, an index buffer
// 0 1 2 3 2 1 lets Metal use the finished vertices again.
//
// This decides whether that holds. The shader may use its vertex number only as
// number / 6 and number % 6, counted from the first vertex of the draw, and must
// not write memory. Then both corners are put in place of number % 6 and
// followed through the code. Every output, branch and address must receive the
// same value. Only whole numbers and selections are worked out here. Arithmetic
// on fractions has to get equal inputs, so the answer does not depend on how
// this code rounds. Metal's compiler comes later, and nothing here can speak for
// it. Whatever is not understood means no. Included by dxbc_converter.cpp only.

#include "llvm/ADT/DenseMap.h"
#include "llvm/ADT/PostOrderIterator.h"
#include "llvm/ADT/SmallPtrSet.h"
#include "llvm/Analysis/InstructionSimplify.h"
#include "llvm/Analysis/ValueTracking.h"
#include "llvm/IR/Constants.h"
#include "llvm/IR/InstIterator.h"
#include "llvm/IR/Instructions.h"
#include "llvm/IR/IntrinsicInst.h"
#include "llvm/IR/Metadata.h"
#include "llvm/IR/Module.h"
#include "llvm/IR/PatternMatch.h"

namespace llvm::air {

namespace quads {

// The same shader run for two corners. A value maps to what it is in each run:
// a constant, or a value that both runs share. Null means it could not be told.
class TwoCorners {
  using Pair = std::array<Value *, 2>;
  const SimplifyQuery query;
  DenseMap<Value *, Pair> known;
  SmallPtrSet<Value *, 32> passed;

  Pair of(Value *v) const {
    auto it = known.find(v);
    return it == known.end() ? Pair{v, v} : it->second;
  }

  static bool whole(Type *t) { return t->isIntOrIntVectorTy(); }

  Value *simplify(Instruction &i, ArrayRef<Value *> ops, unsigned run) const {
    Value *v = nullptr;
    if (auto *s = dyn_cast<SelectInst>(&i)) {
      auto *c = dyn_cast_or_null<Constant>(ops[0]);
      if (c && c->isAllOnesValue())
        v = ops[1];
      else if (c && c->isNullValue())
        v = ops[2];
      else if (!whole(s->getType()) || is_contained(ops, nullptr))
        return nullptr;
      if (v || (c && (c->isAllOnesValue() || c->isNullValue())))
        return v;
    }
    if (is_contained(ops, nullptr) || !whole(i.getType()) ||
        !all_of(i.operand_values(), [](Value *v) { return whole(v->getType()); }) || isa<CallBase>(i) || isa<PHINode>(i))
      return nullptr;
    v = simplifyInstructionWithOperands(&i, ops, query);
    if (!v || isa<UndefValue>(v) || (isa<Constant>(v) && cast<Constant>(v)->containsUndefOrPoisonElement()))
      return nullptr;
    // It can name an operand of an operand, which may itself differ by corner.
    return isa<Instruction>(v) && !passed.count(v) ? nullptr : of(v)[run];
  }

public:
  explicit TwoCorners(const DataLayout &layout) : query(SimplifyQuery(layout).getWithoutUndef()) {}

  // number is the only value that differs. Of the instructions that use it, rows
  // are the same for all six corners, and the others give the corner.
  bool same(Function &f, Value *number, ArrayRef<Instruction *> uses, unsigned a, unsigned b) {
    known[number] = {};
    for (auto *i : uses)
      known[i] = i->getOpcode() == Instruction::UDiv ? Pair{i, i} : Pair{ConstantInt::get(i->getType(), a), ConstantInt::get(i->getType(), b)};
    for (auto *block : ReversePostOrderTraversal<Function *>(&f)) {
      for (auto &i : *block) {
        passed.insert(&i);
        if (known.count(&i))
          continue;
        SmallVector<Value *, 8> ops[2];
        bool touched = false, equal = true;
        for (Value *v : i.operand_values()) {
          const auto pair = of(v);
          touched |= pair[0] != v || pair[1] != v;
          equal &= pair[0] && pair[0] == pair[1];
          for (unsigned run : {0, 1})
            ops[run].push_back(pair[run]);
        }
        if (!touched)
          continue;
        // Stores, branches and returns. So both runs take the same way, and a
        // phi only needs the same value from each side.
        if (i.isTerminator() || i.getType()->isVoidTy()) {
          if (!equal)
            return false;
          continue;
        }
        Pair out{simplify(i, ops[0], 0), simplify(i, ops[1], 1)};
        known[&i] = out[0] && out[1] ? out : equal ? Pair{&i, &i} : Pair{};
      }
    }
    // A value that comes around a loop was not known yet when its phi was read.
    for (auto &i : instructions(f))
      if (auto *phi = dyn_cast<PHINode>(&i))
        if (of(phi)[0] && !all_of(phi->incoming_values(), [&](Value *v) { return of(v)[0] && of(v)[0] == of(v)[1]; }))
          return false;
    return true;
  }
};

// Memory that only this vertex can see.
inline bool ownMemory(const Value *address) { return isa<AllocaInst>(getUnderlyingObject(address)); }

inline bool plain(const Instruction &i) {
  if (auto *s = dyn_cast<StoreInst>(&i))
    return s->isSimple() && ownMemory(s->getPointerOperand());
  if (auto *l = dyn_cast<LoadInst>(&i))
    return l->isSimple();
  if (auto *call = dyn_cast<CallBase>(&i)) {
    if (i.isLifetimeStartOrEnd())
      return true;
    auto *f = call->getCalledFunction();
    // A SIMD group holds other vertices once some are shared, and its functions
    // count as free of side effects. They are known by name only, so a new kind
    // has to be added here. A function with a body could hide one. Texture samples
    // count as such an operation too, but only for slopes in a pixel shader.
    if (!f || !f->isDeclaration() || f->getName().contains("simd") || f->getName().contains("quad") || f->getName().contains("wave") ||
        (call->isConvergent() && !f->getName().startswith("air.sample_") && !f->getName().startswith("air.gather_")))
      return false;
  }
  return !i.mayWriteToMemory();
}

} // namespace quads

// True if corners 4 and 5 of every quad repeat corners 2 and 1. Call it before
// anything else gives the vertex number another use.
inline bool
repeatsCorners(Module &m) {
  using namespace PatternMatch;
  auto *stage = m.getNamedMetadata("air.vertex");
  if (!stage || stage->getNumOperands() != 1 || stage->getOperand(0)->getNumOperands() < 3)
    return false;
  auto *f = mdconst::dyn_extract_or_null<Function>(stage->getOperand(0)->getOperand(0));
  auto *inputs = dyn_cast_or_null<MDNode>(stage->getOperand(0)->getOperand(2));
  if (!f || f->isDeclaration() || !inputs)
    return false;
  Argument *number = nullptr, *base = nullptr;
  SmallPtrSet<const Argument *, 32> named;
  for (auto &op : inputs->operands()) {
    auto *record = dyn_cast_or_null<MDNode>(op);
    if (!record || record->getNumOperands() < 2)
      return false;
    auto *index = mdconst::dyn_extract_or_null<ConstantInt>(record->getOperand(0));
    auto *kind = dyn_cast_or_null<MDString>(record->getOperand(1));
    if (!index || index->getZExtValue() >= f->arg_size() || !kind)
      return false;
    auto *arg = f->getArg(index->getZExtValue());
    named.insert(arg);
    const auto name = kind->getString();
    if (name == "air.vertex_id")
      number = arg;
    else if (name == "air.base_vertex")
      base = arg;
    else if (name != "air.instance_id" && name != "air.base_instance" && name != "air.buffer" &&
             name != "air.indirect_buffer" && name != "air.texture" && name != "air.sampler" && !arg->use_empty())
      return false; // Fetched by number, perhaps.
  }
  if (!number || !base || !number->getType()->isIntegerTy(32))
    return false;
  if (!all_of(f->args(), [&](const Argument &a) { return a.use_empty() || named.count(&a); }))
    return false; // Nobody says what it is.
  // The optimizer leaves one subtraction. Two would do no harm, but nobody has seen that.
  if (!number->hasOneUser() || !match(*number->user_begin(), m_Sub(m_Specific(number), m_Specific(base))))
    return false;
  auto *own = cast<Instruction>(*number->user_begin());
  SmallVector<Instruction *, 4> uses;
  bool corner = false;
  for (auto *u : own->users()) {
    const bool rest = match(u, m_URem(m_Specific(own), m_SpecificInt(6)));
    if (!rest && !match(u, m_UDiv(m_Specific(own), m_SpecificInt(6))))
      return false;
    corner |= rest;
    uses.push_back(cast<Instruction>(u));
  }
  if (!corner || !all_of(instructions(*f), quads::plain))
    return false;
  const auto &layout = m.getDataLayout();
  return quads::TwoCorners(layout).same(*f, own, uses, 2, 4) && quads::TwoCorners(layout).same(*f, own, uses, 1, 5);
}

} // namespace llvm::air
