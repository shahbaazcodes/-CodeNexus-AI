import os

# Set CODENEXUS_API_KEY for tests so API key middleware works
# This is a test-only configuration; the key is not a real secret.
os.environ.setdefault("CODENEXUS_API_KEY", "test-code-nexus-api-key-12345")
