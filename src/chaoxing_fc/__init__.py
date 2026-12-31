"""Read-only Chaoxing CLI and client package."""

from .client import ChaoxingClient
from .config import Settings
from .errors import ChaoxingAuthError, ChaoxingError

__version__ = "0.7.0"

__all__ = [
    "ChaoxingAuthError",
    "ChaoxingClient",
    "ChaoxingError",
    "Settings",
    "__version__",
]
