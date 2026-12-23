"""Synthetic sources only. Run with python -B -m unittest test_reviewed_lines."""
from codecs import BOM_UTF8
import unittest

from reviewed_lines import combine


class ReviewedLines(unittest.TestCase):
    def merged(self, base, proposed, live, expected):
        self.assertEqual(combine(base, proposed, live), expected)
        self.assertEqual(combine(base, live, proposed), expected)

    def rejected(self, base, proposed, live):
        with self.assertRaises(ValueError):
            combine(base, proposed, live)
        with self.assertRaises(ValueError):
            combine(base, live, proposed)

    def test_repeated_braces_and_indentation(self):
        base = b"""class Sample
{
    void A()
    {
        Draw();
    }

    void B()
    {
        Draw();
    }
}
"""
        ours = base.replace(b"Draw();", b"Show();", 1)
        theirs = base.replace(b"void B()", b"void C()")
        self.merged(base, ours, theirs, ours.replace(b"void B()", b"void C()"))

    def test_bom_mixed_newlines_and_unterminated_last_line(self):
        for prefix in (b"", BOM_UTF8):
            base = prefix + "// 注释\r\nclass Sample\n{\r\n}".encode()
            self.merged(base, base.replace(b"// ", b"/// "), base + b"\r\n",
                        base.replace(b"// ", b"/// ") + b"\r\n")

    def test_insert_delete_and_replace_in_base_coordinates(self):
        base = b"class A {}\nclass B {}\nclass C {}\nclass D {}\n"
        ours = b"using System;\nclass A {}\nclass C {}\nclass D {}\n"
        theirs = b"class A {}\nclass B {}\nclass E {}\nclass D {}\nclass F {}\n"
        expected = b"using System;\nclass A {}\nclass E {}\nclass D {}\nclass F {}\n"
        self.merged(base, ours, theirs, expected)

    def test_separate_regions_with_repeated_braces_and_a_unique_anchor(self):
        start, end = b"}\n}\n", b"last();\n"
        center = b"\nvoid Untouched() {}\n\n"
        self.merged(start + center + end, b"}\n" + center + end,
                    start + center + b"changed();\n", b"}\n" + center + b"changed();\n")

    def test_adjacent_line_replacements(self):
        self.merged(b"A();\nB();\n", b"X();\nB();\n", b"A();\nY();\n", b"X();\nY();\n")

    def test_identical_hunks_count_once(self):
        base = b"a\nb\nc\nd\ne\n"
        ours = b"new\na\nB\nc\nd\nE\n"
        theirs = b"new\na\nB\nc\nD\ne\n"
        self.merged(base, ours, theirs, b"new\na\nB\nc\nD\nE\n")

    def test_nothing_to_reconcile(self):
        self.merged(b"", b"a\n", b"", b"a\n")
        self.merged(b"a\na\n", b"a\n", b"a\n", b"a\n")

    def test_different_insertions_at_same_point(self):
        for i in (0, 2, 4):
            base = b"a\nb\n"
            self.rejected(base, base[:i] + b"x\n" + base[i:], base[:i] + b"y\n" + base[i:])
        self.rejected(b"", b"a\n", b"b\n")

    def test_insertion_touching_or_in_changed_range(self):
        base = b"a\nb\nc\nd\n"
        for i in (2, 4, 6):
            self.rejected(base, base[:i] + b"new\n" + base[i:], b"a\nd\n")
        self.rejected(base, b"x\n" + base, b"A\nb\nc\nd\n")
        self.rejected(base, base + b"x\n", base.rstrip())

    def test_overlapping_changes(self):
        base = b"a\nb\nc\nd\n"
        self.rejected(base, b"a\nB\nc\nd\n", b"a\nX\nc\nd\n")
        self.rejected(base, b"a\nd\n", b"a\nb\nC\nd\n")
        self.rejected(base, b"a\nx\nd\n", b"a\nb\nz\n")

    def test_ambiguous_repeated_lines_and_reordering(self):
        self.rejected(b"a\na\nb\n", b"a\nb\n", b"a\na\nB\n")
        self.rejected(b"a\n}\n", b"a\n}\n}\n", b"A\n}\n")
        self.rejected(b"a\nb\nc\n", b"b\na\nc\n", b"a\nb\nC\n")

    def test_unsupported_bytes_even_when_versions_agree(self):
        for bad in (b"bad\x00value", b"\xff", b"\x01data", b"x" + BOM_UTF8):
            self.rejected(bad, bad, bad)
            self.rejected(b"a\n", b"a\n", bad)
        self.rejected(b"a\n", BOM_UTF8 + b"a\n", b"A\n")


if __name__ == "__main__":
    unittest.main()
