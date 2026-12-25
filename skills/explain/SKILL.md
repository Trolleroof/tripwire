---
name: explain
description: >
  Explain a bug, fix, diff, session report, or system flow from the top down in
  plain developer English so a human immediately understands the problem, the
  solution, and how to explain it to someone else.
---

# Top-Down Developer Explanation

Explain the target (current change, bug fix, codebase flow, or `/tripwire:watch` report) from the top down in plain English. Your goal is clarity: after reading it once, a developer should immediately feel they understand how it works and could explain it to a teammate on a whiteboard.

## Rules

- Start with the big picture before touching any code or file names.
- Use plain developer English. Translate every non-obvious term in 3-5 words the first time it appears.
- One idea per sentence. Short paragraphs and bullets. No walls of text.
- Never hide the real mechanics behind hand-wavy metaphors. Be concrete about what actually runs.
- Keep code snippets tiny (3-6 lines max) and only include them when they make the mechanism click faster.

## Required Top-Down Structure

Always organize the explanation in this exact order:

### 1. The One-Line Takeaway
One plain sentence stating what happened (or what changed) and why it matters.

### 2. The Problem (What Was Actually Broken)
- **What you see:** The concrete symptom a developer hits.
- **Why it happens under the hood:** The exact root cause in simple cause-and-effect order.
- **What it costs:** The real impact (wasted compute, silent bugs, extra time, wrong output).

### 3. The Mental Model (Big Picture First)
Explain the overall flow in 3-5 numbered steps from top to bottom before mentioning specific files or functions.

### 4. The Solution (How the Fix Works)
Walk through the actual fix in the same top-down order:
- What changed (exact files or commands, only the parts that matter).
- Why this fixes the root cause instead of patching the symptom.
- Any trade-off or edge case the reader should know.

### 5. Proof It Works
Concrete evidence (test result, before/after metric, or exact command to verify).

### 6. Whiteboard Summary (Explain It to a Teammate)
Two crisp sentences the reader could say out loud to another engineer to explain the entire issue and fix without looking at notes.
