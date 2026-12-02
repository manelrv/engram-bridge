"""Exception types. The exit code of the CLI is derived from the type."""


class BridgeError(Exception):
    """A runtime failure (exit code 1)."""


class ConfigError(BridgeError):
    """Invalid usage or configuration (exit code 2)."""


class SafetyError(BridgeError):
    """A guard refused to continue; nothing was pushed (exit code 3)."""


class SecretError(SafetyError):
    """A token could not be resolved from its configured source."""


class ParseError(BridgeError):
    """Engram output did not match the supported format (fail closed)."""
