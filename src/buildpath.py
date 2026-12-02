"""Puts <repo>/build on sys.path: the generated, machine-local pieces live there (xed.cpython-*.so, the XED
decoder as a Python extension; instrData/, the per-architecture tables from convertXML.py). See environment.md."""
import os, sys
BUILD = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'build')
if BUILD not in sys.path:
   sys.path.insert(0, BUILD)
