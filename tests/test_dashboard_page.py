"""The dashboard page stays accessible: named controls, visible focus, themed colours."""

import re
from pathlib import Path

PAGE = (Path(__file__).parent.parent / "src" / "thrift_router" / "web" / "index.html").read_text(encoding="utf-8")


def test_every_field_outside_a_label_has_a_name():
    for control_id in ("auditPath", "benchExample", "benchSpec", "nxGoal", "nxMode", "prompt", "ruleName", "attachBtn"):
        tag = re.search(rf'<[^>]*id="{control_id}"[^>]*>', PAGE).group(0)
        assert "aria-label=" in tag, control_id


def test_keyboard_users_get_a_focus_ring_a_skip_link_and_the_current_section():
    assert ":focus-visible{outline:" in PAGE and 'class="skip" href="#main"' in PAGE and 'aria-current="page"' in PAGE


def test_text_colours_come_from_theme_tokens_with_readable_contrast():
    assert "color:var(--on-gold)" in PAGE and "--gold-ink:#8a5f0c" in PAGE and "--gold-ink:#e0aa45" in PAGE
    assert "#e5e7eb" not in PAGE and "#10a37f" not in PAGE  # colours that ignored the dark theme
    assert "prefers-reduced-motion" in PAGE
