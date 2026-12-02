# uiCA (uops.info Code Analyzer)

uiCA is a simulator that can predict the throughput of basic blocks on recent Intel microarchitectures.
In addition to that, it also provides insights into how the code is executed.

uiCA is based on data from [uops.info](https://www.uops.info), combined with a detailed pipeline model.
Like related tools, it assumes that all memory accesses result in cache hits.

Details on uiCA's pipeline model, as well as a comparison with similar tools, can be found in our paper [uiCA: Accurate Throughput Prediction of Basic Blocks on Recent Intel Microarchitectures](https://dl.acm.org/doi/pdf/10.1145/3524059.3532396).

## This fork

uiCA plus an execution-driven memory-system model (`-state`), an `EMR` (Golden Cove) target and SMT mode, calibrated
against measurements on a Xeon Max 9462 (HBM). Start here:

- `environment.md`: setup (`scripts/setup_env.sh` for the simulator, `scripts/build_native.sh` for the native
  programs, `scripts/setup_hbm.sh` for the machine).
- `usage.md`: repo layout, how to simulate, check the model against the ground truth, and measure.
- `reports/MODEL_DESIGN.md`: state of the memory model; `reports/CHANGES.md`: changes vs upstream uiCA.

Upstream web interface: [uiCA.uops.info](https://uiCA.uops.info).

## Example Usage

    echo ".intel_syntax noprefix; l: add rax, rbx; add rbx, rax; dec r15; jnz l" > build/t.s
    as build/t.s -o build/t.o
    .venv/bin/python src/uiCA.py build/t.o -arch SKL

## Command-Line Options

The following parameters are optional. Parameter names may be abbreviated if the abbreviation is unique (e.g., `-ar` may be used instead of `-arch`).

| Option                       | Description |
|------------------------------|-------------|
| `-arch`                  | The microarchitecture of the simulated CPU. Available microarchitectures: `SNB`, `IVB`, `HSW`, `BDW`, `SKL`, `SKX`, `KBL`, `CFL`, `CLX`, `ICL`, `TGL`, `RKL`. Alternatively, you can use `all` to get an overview of the throughputs for all supported microarchitectures.  `[Default: all]` |
| `-iacaMarkers`           | Analyze only the code that is between the `IACA_START` and `IACA_END` markers of Intel's [IACA](https://software.intel.com/content/www/us/en/develop/articles/intel-architecture-code-analyzer.html) tool. |
| `-raw`                   | Analyze a file that directly contains the machine code of the benchmark, but no headers or other data. |
| `-trace <filename.html>` | Generate an HTML file that contains a table with a cycle-by-cycle view of how the instructions are executed. |
| `-graph <filename.html>` | Generate an HTML file that contains a graph with various performance-related events.  |
| `-depGraph <filename.x>` | Output the dependency graph; the format is determined by the filename extension (e.g., svg, png, dot, etc.)  |
| `-alignmentOffset`       | Alignment offset (relative to a 64-Byte cache line). The option `all` provides an overview of the throughputs for all possible alignment offsets. `[Default: 0]` |
| `-TPonly`                | Output only the throughput prediction. |
| `-minIterations <n>`     | Simulate at least n iterations of the code. `[Default: 10]`. |
| `-minCycles <n>`         | Simulate at least n cycles. `[Default: 500]`. |
| `-simpleFrontEnd`        | Simulate a simple front end that is only limited by the issue width. |
| `-noMicroFusion`         | Simulate a CPU variant that does not support micro-fusion. |
| `-noMacroFusion`         | Simulate a CPU variant that does not support macro-fusion. |
