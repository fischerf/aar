# aar on Terminal-Bench 2.1: comparison with the Harness Leaderboard

## What was tested

- **Harness under test:** [aar](https://github.com/fischerf/aar) 0.5.6, a coding-agent harness, run through its own Harbor agent adapter.
- **Reference:** the [Harness Leaderboard](https://huggingface.co/spaces/harness-hub/harness-leaderboard) on Hugging Face (`harness-hub/harness-leaderboard`, by Joel Niklaus and Younes Belkada), release **v0.1.17** (2026-12-12). The board measures which coding-agent harness to run a given open model in: same model and weights, same reasoning effort, same tasks, time limits and grading for every harness, three attempts per task. Its comparison data here are the trials it counts at v0.1.17 (the `results/` folder of its public bucket) for the cell **Qwen4-35B-A3B-FP8, reasoning effort high, Terminal-Bench 2.1**, for all **20 harnesses** on the board: antigravity, claude-code, cline, codex, copilot-cli, deepseek-harness, fx, grok-build, hermes, kimi-code, mini-swe-agent, mistral-vibe, oh-my-pi, openclaw, opencode, openhands-sdk, pi, qwen-code, reasonix, zcode.
- **Test suite:** **Terminal-Bench 2.1** ([harbor-framework/terminal-bench-2-1](https://github.com/harbor-framework/terminal-bench-2-1), commit `d49e28f1e4ddd13d289e85a5f312a66750951932`, the commit the leaderboard pins): terminal tasks covering building, debugging, configuring and research, each in its own Docker container with its own time limit and a hidden test that grades the result. Upstream has 89 tasks; the leaderboard excludes `qemu-startup` and `qemu-alpine-ssh` (they need a patched QEMU image), which leaves 87.
- **Task selection:** the leaderboard's **pilot subset**, 50 of the 87 tasks, drawn by the leaderboard stratified by difficulty (2 easy, 31 medium, 17 hard; seed 20261014). The task list is in the per-task table below. aar ran exactly these 50; the leaderboard numbers are the same 50 tasks taken from its full 87-task runs.
- **Runner:** Harbor 0.24.0, the version the leaderboard uses, with the tasks' own time limits and graders, locally in Docker (WSL) instead of HF Sandbox.
- **Not tested:** the leaderboard's second suite, DeepSWE v1.1, and its other models.

## Setup

| | aar | Leaderboard |
|---|---|---|
| Tasks | 50 of 87 (the leaderboard's pilot subset) | the same 50 tasks, out of all 87 |
| Model | Qwen4-35B-A3B, UD-IQ4_XS (4-bit), local server | Qwen/Qwen4-35B-A3B-FP8 via HF endpoint |
| Context | 128K | up to 1M |
| Attempts per task | 1 | 3 (passed = mean over the attempts) |
| Reasoning | high | high |
| Time limits, grading | Harbor 0.24.0 with the task limits | the same |
| Token counting | aar's session log (every call with its full prompt) | metering proxy, cache hits included |
| Version | aar 0.5.6 | Leaderboard v0.1.17, 20 harnesses |
| Image input | off (`supports_vision: false`) | on or off depending on the harness |

The comparison is a point of reference, not a ranking: one attempt instead of three, a different quantisation format and a smaller context window. On the leaderboard, the median harness changes 22 % of its results between two attempts at a task (`rerun_flip`, 15 % to 30 %); a difference of one or two tasks is therefore chance.

## Result

**aar: 36 of 50 passed (72 %), rank 1 of 21.** Median of the other 20 harnesses: 30.0.

| # | Harness | Passed | Rate | Tokens per task | of which output | Model calls | Model time (s) | Run time (s) | Output tokens/s |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | **aar** | **36.0** | 72 % | 1.28 M | 45.1 k | 33.8 | 360 | 727 | 125 |
| 2 | codex | 34.0 | 68 % | 2.94 M | 29.6 k | 39.4 | 360 | 578 | 82 |
| 3 | mini-swe-agent | 34.0 | 68 % | 2.66 M | 37.5 k | 42.8 | 442 | 694 | 85 |
| 4 | copilot-cli | 33.3 | 67 % | 1.40 M | 30.1 k | 26.2 | 351 | 553 | 86 |
| 5 | fx | 32.7 | 65 % | 2.27 M | 42.4 k | 33.0 | 514 | 756 | 83 |
| 6 | kimi-code | 32.7 | 65 % | 2.07 M | 38.1 k | 29.8 | 466 | 708 | 82 |
| 7 | cline | 31.7 | 63 % | 2.11 M | 42.8 k | 35.4 | 477 | 669 | 90 |
| 8 | qwen-code | 31.3 | 63 % | 2.06 M | 52.9 k | 27.6 | 696 | 905 | 76 |
| 9 | openhands-sdk | 31.0 | 62 % | 2.10 M | 42.8 k | 33.9 | 558 | 930 | 77 |
| 10 | hermes | 30.3 | 61 % | 1.74 M | 46.1 k | 26.4 | 564 | 850 | 82 |
| 11 | pi | 30.0 | 60 % | 1.46 M | 31.2 k | 28.1 | 371 | 730 | 84 |
| 12 | reasonix | 30.0 | 60 % | 1.87 M | 52.1 k | 32.9 | 604 | 800 | 86 |
| 13 | antigravity | 29.7 | 59 % | 4.65 M | 44.1 k | 49.7 | 529 | 737 | 83 |
| 14 | openclaw | 29.3 | 59 % | 2.01 M | 41.7 k | 31.1 | 496 | 700 | 84 |
| 15 | zcode | 29.0 | 58 % | 1.65 M | 43.6 k | 31.5 | 540 | 871 | 81 |
| 16 | claude-code | 28.7 | 57 % | 2.16 M | 60.8 k | 29.0 | 722 | 967 | 84 |
| 17 | grok-build | 28.7 | 57 % | 2.04 M | 50.1 k | 37.5 | 602 | 957 | 83 |
| 18 | deepseek-harness | 27.3 | 55 % | 1.99 M | 55.2 k | 31.9 | 656 | 940 | 84 |
| 19 | oh-my-pi | 27.3 | 55 % | 2.08 M | 50.4 k | 28.8 | 633 | 793 | 80 |
| 20 | opencode | 26.3 | 53 % | 2.17 M | 55.7 k | 31.8 | 684 | 933 | 81 |
| 21 | mistral-vibe | 21.3 | 43 % | 1.02 M | 30.8 k | 22.8 | 693 | 887 | 44 |

Averaged per task and attempt; run time is the agent's time until it finished or hit the time limit.

## Usage and speed

| | aar | Median of the others | aar relative |
|---|---:|---:|---:|
| Tokens per task (input + output) | 1.28 M | 2.07 M | 0.62 × |
| Output tokens per task | 45.1 k | 43.2 k | 1.05 × |
| Model calls per task | 33.8 | 31.7 | 1.07 × |
| Model time per task | 360 s | 549 s | 0.66 × |
| Run time per task | 727 s | 796 s | 0.91 × |
| Output tokens per second of model time | 125 | 83 | 1.51 × |
| Output tokens per passed task | 62.7 k | 73.2 k | |

Totals for aar: 61.5 M input tokens, 2.26 M output tokens, 1,690 model calls, 1,785 tool calls, 10.1 h of agent time, 9 compactions. Cost: none, the model ran locally.

Model time includes prompt processing. The higher speed comes from the local server (4-bit model, one request at a time), not from aar; the leaderboard runs went through a rented endpoint. Fewer input tokens for the same number of calls, on the other hand, means aar sends shorter prompts.

## Per task

| Task | aar | Leaderboard passed | aar run time (s) | Leaderboard median (s) | aar tokens (M) | Leaderboard median (M) | Ended by |
|---|:---:|---:|---:|---:|---:|---:|---|
| adaptive-rejection-sampler | ❌ | 48 % | 956 | 756 | 0.19 | 0.79 | time limit |
| break-filter-js-from-html | ✅ | 97 % | 49 | 216 | 0.07 | 0.28 |  |
| build-pmars | ✅ | 75 % | 85 | 184 | 0.21 | 0.76 |  |
| caffe-cifar-10 | ❌ | 48 % | 3,350 | 2,591 | 1.79 | 4.37 |  |
| cancel-async-tasks | ✅ | 75 % | 186 | 264 | 0.29 | 0.37 |  |
| chess-best-move | ✅ | 60 % | 378 | 475 | 0.92 | 0.44 |  |
| circuit-fibsqrt | ✅ | 80 % | 875 | 2,159 | 3.55 | 4.66 |  |
| code-from-image | ✅ | 93 % | 284 | 12 | 1.15 | 0.04 |  |
| compile-compcert | ✅ | 48 % | 2,447 | 2,183 | 5.98 | 3.32 |  |
| configure-git-webserver | ❌ | 20 % | 102 | 153 | 0.20 | 0.28 |  |
| constraints-scheduling | ✅ | 98 % | 65 | 73 | 0.11 | 0.09 |  |
| custom-memory-heap-crash | ✅ | 97 % | 311 | 447 | 1.65 | 1.08 |  |
| dna-insert | ❌ | 22 % | 250 | 468 | 1.32 | 0.75 |  |
| fix-code-vulnerability | ✅ | 97 % | 38 | 62 | 0.20 | 0.20 |  |
| fix-ocaml-gc | ✅ | 20 % | 800 | 1,164 | 2.71 | 5.42 |  |
| git-leak-recovery | ✅ | 100 % | 23 | 53 | 0.03 | 0.11 |  |
| git-multibranch | ✅ | 92 % | 243 | 155 | 0.11 | 0.40 |  |
| gpt2-codegolf | ❌ | 0 % | 119 | 910 | 0.15 | 0.98 |  |
| hf-model-inference | ✅ | 67 % | 119 | 73 | 0.04 | 0.14 |  |
| largest-eigenval | ❌ | 28 % | 957 | 910 | 2.51 | 1.79 | time limit |
| log-summary-date-ranges | ✅ | 100 % | 15 | 33 | 0.04 | 0.07 |  |
| make-doom-for-mips | ❌ | 0 % | 955 | 910 | 2.56 | 3.47 | time limit |
| make-mips-interpreter | ❌ | 0 % | 1,922 | 1,810 | 4.76 | 7.14 | time limit |
| model-extraction-relu-logits | ❌ | 35 % | 957 | 910 | 1.91 | 0.47 | time limit |
| modernize-scientific-stack | ✅ | 100 % | 18 | 39 | 0.02 | 0.08 |  |
| mteb-retrieve | ❌ | 28 % | 54 | 225 | 0.03 | 0.32 |  |
| openssl-selfsigned-cert | ✅ | 60 % | 20 | 52 | 0.03 | 0.11 |  |
| overfull-hbox | ✅ | 57 % | 180 | 597 | 0.52 | 0.65 |  |
| path-tracing | ❌ | 63 % | 1,800 | 1,491 | 1.59 | 3.39 | time limit |
| polyglot-c-py | ✅ | 98 % | 87 | 199 | 0.11 | 0.26 |  |
| polyglot-rust-c | ✅ | 80 % | 278 | 401 | 0.34 | 0.26 |  |
| portfolio-optimization | ✅ | 98 % | 304 | 411 | 0.32 | 0.65 |  |
| protein-assembly | ❌ | 35 % | 1,800 | 1,753 | 1.32 | 3.19 | time limit |
| prove-plus-comm | ✅ | 100 % | 20 | 29 | 0.02 | 0.07 |  |
| pypi-server | ✅ | 58 % | 28 | 102 | 0.02 | 0.19 |  |
| pytorch-model-recovery | ✅ | 88 % | 51 | 169 | 0.07 | 0.24 |  |
| raman-fitting | ❌ | 3 % | 900 | 900 | 1.50 | 1.14 | time limit |
| regex-chess | ✅ | 27 % | 3,643 | 3,605 | 5.95 | 9.14 | time limit |
| rstan-to-pystan | ✅ | 75 % | 703 | 1,411 | 0.30 | 1.63 |  |
| sam-cell-seg | ✅ | 45 % | 431 | 718 | 0.62 | 1.87 |  |
| sanitize-git-repo | ✅ | 67 % | 62 | 150 | 0.33 | 0.54 |  |
| schemelike-metacircular-eval | ✅ | 55 % | 2,400 | 2,401 | 6.50 | 6.40 | time limit |
| sparql-university | ✅ | 80 % | 37 | 186 | 0.06 | 0.48 |  |
| sqlite-db-truncate | ✅ | 80 % | 180 | 451 | 0.22 | 0.28 |  |
| sqlite-with-gcov | ✅ | 98 % | 221 | 138 | 0.06 | 0.22 |  |
| torch-pipeline-parallelism | ✅ | 10 % | 139 | 686 | 0.07 | 1.08 |  |
| train-fasttext | ❌ | 15 % | 3,600 | 3,600 | 0.09 | 1.22 | time limit |
| tune-mjcf | ✅ | 30 % | 379 | 901 | 0.68 | 2.19 |  |
| vulnerable-secret | ✅ | 100 % | 45 | 84 | 0.09 | 0.17 |  |
| winning-avg-corewars | ✅ | 42 % | 3,460 | 3,601 | 10.50 | 9.07 |  |

"Time limit" on a passed task: the result was in place before the limit.

The other harnesses solve `code-from-image` in a median of 12 s with 4 model calls: they evidently pass the image straight to the model. aar ran with image input switched off and had to read the image with scripts.

Passed although fewer than half pass on the leaderboard: `compile-compcert`, `fix-ocaml-gc`, `regex-chess`, `sam-cell-seg`, `torch-pipeline-parallelism`, `tune-mjcf`, `winning-avg-corewars`.

Failed although at least 70 % pass on the leaderboard: none.
