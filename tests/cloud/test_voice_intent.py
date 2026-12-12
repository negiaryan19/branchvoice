"""Unit coverage for deterministic voice cleanup and intent extraction."""
from backend.cloud.voice import build_voice_intent, clean_transcript, structure_intent


def test_cleanup_removes_fillers_and_normalizes_technical_aliases():
    assert clean_transcript(
        "Umm, matlab branch voice ke back end pie test chalao, actually."
    ) == "BranchVoice ke backend pytest chalao."


def test_backend_check_intent_uses_fixed_command_and_local_repo_alias():
    intent = build_voice_intent(
        "Please current repo ke backend tests chalao"
    )
    assert intent == {
        "raw_text": "Please current repo ke backend tests chalao",
        "clean_text": "Please current repo ke backend tests chalao",
        "action": "run_docker_check",
        "target": ".",
        "command": "pytest tests/backend -q",
        "params": {"source": "voice", "scope": "backend"},
    }


def test_unknown_intent_never_invents_a_command():
    intent = structure_intent("Explain this architecture")
    assert intent["action"] == "unknown"
    assert intent["command"] is None
    assert intent["params"] == {"source": "voice"}


def test_github_pr_intent_is_connector_action_without_shell_command():
    intent = structure_intent("Pull request draft banao")
    assert intent["action"] == "mcp_github_pr"
    assert intent["command"] is None


def test_whisper_hinglish_variant_maps_through_dictionary():
    intent = build_voice_intent("Um, current repo ke backend tests chaleo.")
    assert intent["clean_text"] == "current repo ke backend tests chalao."
    assert intent["action"] == "run_docker_check"
    assert intent["command"] == "pytest tests/backend -q"


def test_path_alias_stays_literal_for_trusted_sentinel_resolution():
    intent = structure_intent("downloads folder ke files dikhao")
    assert intent["action"] == "list_files"
    assert intent["target"] == "~/Downloads"
