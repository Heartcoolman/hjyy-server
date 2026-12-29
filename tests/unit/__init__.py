"""Optional checks against the original archive can be disabled for isolated runs."""
import os
import unittest

requires_archive = unittest.skipIf(os.environ.get('HJYY_TEST_NO_ARCHIVE', '1') == '1',
                                   'requires the original TW archive (HJYY_TEST_NO_ARCHIVE=1)')
