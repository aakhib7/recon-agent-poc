"""The one place the agent imports its tracing SDK from.

Every module in recon/ imports DisseqtAgenticClient and SpanType from here, so
moving from the local stand-in to the real Disseqt SDK is this one import:

    from disseqt_stub import DisseqtAgenticClient, SpanType   # PoC stand-in
    # from disseqt import DisseqtAgenticClient, SpanType      # real SDK

The real client also needs its credentials and endpoint configured.
"""
from disseqt_stub import DisseqtAgenticClient, SpanType

__all__ = ["DisseqtAgenticClient", "SpanType"]
