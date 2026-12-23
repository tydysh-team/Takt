"""Shared upload budgets for the HTTP boundary and attachment validation."""

MAX_FILE_SIZE = 10 * 1024 * 1024
MAX_FILES = 5
MAX_HOMEWORK_BODY = MAX_FILES * MAX_FILE_SIZE + 1024 * 1024
