"""The plugin's version and identity, shared by every client."""

# The plugin API this was built for; plugin.toml's api_version.
PLUGIN_API_VERSION = 2

# Kept in step with plugin.toml by release-please (the marker below); never by hand.
VERSION = "3.0.1"  # x-release-please-version


# Sent to ListenBrainz and the telemetry endpoint instead of the host's default.
USER_AGENT = f"Resonance/{VERSION} (+https://github.com/8bit-echo/resonance)"
