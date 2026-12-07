# SPDX-License-Identifier: MIT
"""Diagnostic logging for recoverable errors that should not interrupt the user."""


def log_ignored(context: str, exc: BaseException) -> None:
    """Write a recovered error to FreeCAD's log (visible when Report view logging is enabled)."""
    try:
        import FreeCAD
    except ImportError:
        return
    FreeCAD.Console.PrintLog(f"BOM Data Editor: {context}: {exc!r}\n")
