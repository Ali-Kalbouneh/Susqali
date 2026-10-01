"""Explicit Decimal context for bounded research calculations."""

from collections.abc import Callable
from decimal import Context, localcontext
from functools import wraps


def decimal_calculation[**P, R](function: Callable[P, R]) -> Callable[P, R]:
    """Isolate precision, exponent bounds and traps from the calling thread.

    Research inputs have at most 36 coefficient digits. The score multiplies
    four such operands; 200 digits also leaves room for aligned penalties.
    """

    @wraps(function)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
        with localcontext(Context(prec=200)):
            return function(*args, **kwargs)

    return wrapped
