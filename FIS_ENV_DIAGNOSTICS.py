# FIS runtime environment diagnostics
import importlib.metadata as metadata
import platform
import sys

PACKAGES = ("matplotlib", "pyparsing", "numpy", "pandas", "Pillow")

print("Python:", sys.version.replace("\n", " "))
print("Platform:", platform.platform())
for package in PACKAGES:
    try:
        print(f"{package}: {metadata.version(package)}")
    except metadata.PackageNotFoundError:
        print(f"{package}: NOT INSTALLED")
