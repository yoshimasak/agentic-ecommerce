try:
    from iryo.kernel._accel import PathIndex, checksum
except ImportError:
    from iryo.kernel._pure import PathIndex, checksum

__all__ = ["PathIndex", "checksum"]
