"""Modules that are still stubs at least import. Implemented ones have their own tests."""

import importlib

import pytest

MODULES = [
    "commands_live",
    "helper",
    "live",
    "storage",
    "watch",
]


@pytest.mark.parametrize("name", MODULES)
def test_module_imports(name: str) -> None:
    importlib.import_module(f"noirate.{name}")
