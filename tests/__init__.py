"""The public test suite needs only the bundled TW tables by default."""
import os

# Apply the same opt-in to geometry workers and archive-only test cases.
os.environ.setdefault('HJYY_TEST_NO_ARCHIVE', '1')
