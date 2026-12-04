"""Exception types. The exit code of the CLI is derived from the type."""


class BridgeError(Exception):
    """A runtime failure (exit code 1)."""


class CommandFailed(BridgeError):
    """engram ran and exited non-zero; keeps the exit code and the raw output for exact matching."""

    def __init__(self, message, returncode, output):
        super().__init__(message)
        self.returncode, self.output = returncode, output


class ConfigError(BridgeError):
    """Invalid usage or configuration (exit code 2)."""


class ConfigNotFound(ConfigError):
    """The config file does not exist; JSON consumers get the stable `code` below."""

    code = "config_not_found"


class SafetyError(BridgeError):
    """A guard refused to continue; nothing was pushed (exit code 3)."""


class SecretError(SafetyError):
    """A token could not be resolved from its configured source."""


class ParseError(BridgeError):
    """Engram output did not match the supported format (fail closed)."""
