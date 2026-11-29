"""Runs before any test file is imported.

analyzer.py creates the Gemini client the moment it is imported, and that needs
a key to exist. These are dummy values, so tests never use (or need) your real one.
"""
import os

os.environ.setdefault("GEMINI_API_KEY", "test-gemini-key")
os.environ.setdefault("API_KEY", "test-api-key")