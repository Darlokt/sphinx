from __future__ import annotations

from rewrite_example.core import Widget as PublicWidget
from rewrite_example.core import helper as renamed_helper


class Child(PublicWidget):
    pass
