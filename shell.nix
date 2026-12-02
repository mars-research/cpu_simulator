# Build environment for bw_roi, pinned so a rebuild gives the binary the ground truth was measured with.
#   nix-shell tests/xmax/native/shell.nix --run 'make -C tests/xmax/native'      (or: cd here; nix-shell --run make)
#
# The code layout of the prefetch-only loops (their 64-byte alignment offsets are part of the truth: make_truth.py
# OFF, bw_roi_loops.s) depends on the compiler and glibc. Every committed run was built in DRAMHiT's nix dev shell:
# nixpkgs = mars-research/nixpkgs e0a42267 (locked by DRAMHiT's flake via mars-std), `gcc` = gcc-wrapper-11.3.0,
# NIX_ENFORCE_NO_NATIVE=0 (else the wrapper strips -march=native), standard hardening flags. This shell pins only
# those pieces. Checked (2026-12-02, `make loops` / loops.py): it reproduces all 32 sweep offsets in make_truth.py
# OFF from the current bw_roi.c, and bw_roi_loops.s (early pads 0-48 runs) from bw_roi.c as of commit cd58b8b.
# Ubuntu's gcc 13 does not: PIE layout, and the loops reload the buffer pointer every iteration (13 % slower).
let
  nixpkgs = builtins.fetchTarball {
    url = "https://github.com/mars-research/nixpkgs/archive/e0a42267f73ea52adc061a64650fddc59906fc99.tar.gz";
    sha256 = "sha256-Cc5hQSMsTzOHmZnYm8OSJ5RNUp22bd5NADWLHorULWQ=";
  };
  pkgs = import nixpkgs { };
in
pkgs.mkShell {
  nativeBuildInputs = [ pkgs.gcc11 pkgs.gnumake pkgs.binutils ];
  buildInputs = [ pkgs.numactl ];
  NIX_ENFORCE_NO_NATIVE = 0;
}
