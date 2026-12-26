"""Run each synthetic UI scenario in its own Node process."""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
requires_node = unittest.skipUnless(shutil.which("node"), "Node.js is required for UI regression checks")


def run_node_ui(script, *, timeout=30):
    result = subprocess.run(["node", f"tests/{script}"], cwd=ROOT, capture_output=True,
                            encoding="utf-8", timeout=timeout)
    if result.returncode:
        raise AssertionError(f"{script} exited with {result.returncode}\n{result.stdout}{result.stderr}")
    return result.stdout
