"""Unit tests never call the live judge (ADR-0031); the gate tests switch it on with a fake."""
import os

os.environ.setdefault("SUPPORT_CHECK", "off")
