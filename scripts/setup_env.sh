#!/usr/bin/env bash
# Sets up the Python side of the simulator (environment.md): .venv, the XED decoder module and the instruction tables.
# Replaces upstream uiCA's setup.sh, which ends with `git submodule deinit` + `rm -rf .git/modules/*` (fatal in a
# submodule checkout such as DRAMHiT's tools/uiCA). Safe to re-run; each step is skipped when its output exists.
#   scripts/setup_env.sh            outputs: .venv/, build/xed.cpython-*.so, build/instrData/
#   FORCE=1 scripts/setup_env.sh    rebuild XED and re-download instructions.xml
# Needs gcc, python3 with venv (+ python3-dev), wget, git.
set -euo pipefail
R=$(readlink -f "$(dirname "$(readlink -f "$0")")/.."); cd "$R"; mkdir -p build
git submodule update --init src/XED-to-XML src/mbuild
[ -x .venv/bin/python ] || python3 -m venv .venv          # also provides setuptools, which the XED build needs
.venv/bin/pip install -q -r "$R/scripts/requirements.txt"
if [ -n "${FORCE:-}" ] || ! ls build/xed.cpython-*.so > /dev/null 2>&1; then
  (cd src/XED-to-XML && ../../.venv/bin/python ./mfile.py --opt=2 --no-encoder pymodule && cp xed.cpython-*.so "$R/build/")
fi
if [ -n "${FORCE:-}" ] || [ ! -f build/instrData/uArchInfo.py ]; then
  wget -q -O build/instructions.xml https://www.uops.info/instructions.xml
  .venv/bin/python src/convertXML.py build/instructions.xml && rm build/instructions.xml   # -> build/instrData/
fi
echo ".intel_syntax noprefix; l: add rax, rbx; add rbx, rax; dec r15; jnz l" > build/setup_check.s
as build/setup_check.s -o build/setup_check.o
echo "check: $(.venv/bin/python src/uiCA.py build/setup_check.o -arch EMR -TPonly) cycles/iteration (expect 2.00)"
