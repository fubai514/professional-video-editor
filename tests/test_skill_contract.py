from pathlib import Path
import re


SKILL_DIR = Path("skills/professional-video-editor")
SKILL_PATH = SKILL_DIR / "SKILL.md"
REFERENCE_NAMES = (
    "editorial-methods.md",
    "audio-and-captions.md",
    "platform-delivery.md",
    "troubleshooting.md",
)


def _read(path: Path) -> str:
    assert path.is_file(), f"required skill file is missing: {path}"
    return path.read_text(encoding="utf-8")


def _frontmatter(text: str) -> list[str]:
    match = re.match(r"\A---\n(.*?)\n---\n", text, flags=re.DOTALL)
    assert match, "SKILL.md must start with YAML frontmatter"
    return [line for line in match.group(1).splitlines() if line.strip()]


def test_skill_contains_required_workflow_gates():
    text = _read(SKILL_PATH)
    for phrase in (
        "intake -> doctor -> init -> inspect -> analyze -> editorial proposal -> user review -> approve -> compile -> render -> qc -> delivery",
        "Never modify source media",
        "Stop and request approval before rendering",
        "Cloud processing requires explicit approval",
        "Run `pve qc` before claiming completion",
        "blanket pre-approval",
        "technical proxy",
    ):
        assert phrase in text


def test_skill_frontmatter_is_minimal_and_trigger_focused():
    lines = _frontmatter(_read(SKILL_PATH))
    assert len(lines) == 2
    assert lines[0] == "name: professional-video-editor"
    assert lines[1].startswith("description: Use when ")
    assert len(lines[1].removeprefix("description: ")) <= 500


def test_skill_defines_intake_proposal_and_baseline_counters():
    text = _read(SKILL_PATH)
    for phrase in (
        "platform",
        "audience",
        "aspect ratio",
        "target duration",
        "tone",
        "required text/branding",
        "music policy",
        "delivery formats",
        "timecoded keep/remove/reorder/B-roll/effect decisions",
        "silence",
        "low motion",
        "model confidence",
        "review/master/low-res/proxy",
        "Direct FFmpeg",
        "ffprobe",
        "manual playback",
        "source contents or metadata",
    ):
        assert phrase in text


def test_skill_links_exactly_the_required_references():
    text = _read(SKILL_PATH)
    reference_dir = SKILL_DIR / "references"
    assert sorted(path.name for path in reference_dir.glob("*.md")) == sorted(REFERENCE_NAMES)
    for name in REFERENCE_NAMES:
        assert f"[references/{name}](references/{name})" in text
        assert _read(reference_dir / name).strip()


def test_openai_metadata_has_required_interface_values():
    text = _read(SKILL_DIR / "agents" / "openai.yaml")
    assert 'display_name: "Professional Video Editor"' in text
    short = re.search(r'^  short_description: "(.+)"$', text, flags=re.MULTILINE)
    assert short and 25 <= len(short.group(1)) <= 64
    prompt = re.search(r'^  default_prompt: "(.+)"$', text, flags=re.MULTILINE)
    assert prompt and "$professional-video-editor" in prompt.group(1)
