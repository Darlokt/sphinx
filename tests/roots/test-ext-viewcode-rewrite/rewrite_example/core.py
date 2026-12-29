from __future__ import annotations

from functools import cached_property, wraps


class Widget:
    """A widget."""

    @property
    def value(self):
        """The widget's value."""
        return 1

    @value.setter
    def value(self, value):
        pass

    @cached_property
    def cached(self):
        """A cached value."""
        return 2

    @staticmethod
    def static():
        """A static method."""

    @classmethod
    def class_method(cls):
        """A class method."""


def helper():
    """A helper."""


def decorate(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        return function(*args, **kwargs)

    return wrapper


@decorate
def decorated():
    """A decorated function."""
