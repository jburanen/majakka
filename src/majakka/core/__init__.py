"""Core platform: features every deployment has, regardless of plugins enabled.

Core owns: the plugin system, inventory model, credentials/secrets resolution,
transports (SSH/HTTP), the job engine, the event bus, persistence, auth, and
the API/UI shell. Anything platform- or OS-specific lives in a plugin.
"""
