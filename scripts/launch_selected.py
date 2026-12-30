#!/usr/bin/env python3
"""Inicializador único de sessão governada para o Command Gateway."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import socket
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

# The launcher must not create import caches before a session is authorized.
sys.dont_write_bytecode = True

# Windows embeddable Python can run with pythonXY._pth isolation, which omits
# the script directory from sys.path. Bootstrap sibling imports explicitly so
# the governed launcher behaves identically under system and portable Python.
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

def launch_selected(pin, args):
    """Stable copy in <root>/control alongside the pinned installer."""
    import subprocess
    import install_command_gateway_host as installer
    root = SCRIPT_DIR.parent
    slot = installer.selected_runtime(root)
    if slot == root or SCRIPT_DIR.name != 'control':
        raise RuntimeError("versão não confirmada")
    receipt = (slot / 'install-receipt.json').read_bytes()
    if hashlib.sha256(receipt).hexdigest() != pin:
        raise RuntimeError("recibo não aprovado")
    record = json.loads(receipt)
    if record['source_commit'] != slot.name or Path(record['install_root']) != slot:
        raise RuntimeError("versão divergente")
    for dst in installer.RUNTIME_MAP.values():
        path = slot / dst
        if path.resolve() != path or installer.sha256_file(path) != record['files'][dst]['sha256']:
            raise RuntimeError("conteúdo divergente")
    if any(a.startswith('--p') for a in args):
        raise RuntimeError("política vinculada à versão")
    return subprocess.run([sys.executable, '-I', '-B', str(slot/'bin/session_launcher.py'),
                           '--policy', str(slot/'config/policy.json'), *args]).returncode


if __name__ == '__main__' and sys.argv[1:2] == ['--selected-receipt-sha256']:
    raise SystemExit(launch_selected(sys.argv[2], sys.argv[3:]))
else:
    raise SystemExit(28)
