"""glibc malloc tuning. Every thread that allocates gets a malloc arena of its own (up to 8 per
core), and freed memory below an arena's top stays with it: after a run of video jobs, gigabytes
of it sit idle in swap. Fewer arenas leave less behind, and trimming hands the rest back. No-ops
without glibc."""

import ctypes

M_ARENA_MAX = -8

try:
    _libc = ctypes.CDLL(None)
    _mallopt, _malloc_trim = _libc.mallopt, _libc.malloc_trim
except (OSError, AttributeError):
    _mallopt = _malloc_trim = None


def limit_arenas(n=4):
    """Only arenas made after this are limited: call it before anything starts threads."""
    if _mallopt:
        _mallopt(M_ARENA_MAX, n)


def trim():
    """Returns free memory in every arena to the system; for after something big is done."""
    if _malloc_trim:
        _malloc_trim(0)
