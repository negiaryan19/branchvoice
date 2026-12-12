"""Live input-boundary tests for the cloud voice transcription route."""
import time

import httpx
import pytest

BASE = "http://cloud-api:8800/api/v1"


@pytest.fixture(scope="module")
def client():
    with httpx.Client(base_url=BASE, timeout=10, trust_env=False) as session:
        for _ in range(50):
            try:
                if session.get("ready").is_success:
                    break
            except httpx.ConnectError:
                pass
            time.sleep(0.2)
        else:
            pytest.fail("Cloud API never became ready")
        yield session


def test_transcription_rejects_non_audio_before_contacting_provider(client):
    response = client.post("voice/transcribe", content=b"not audio", headers={"Content-Type": "text/plain"})
    assert response.status_code == 415
    assert response.json() == {"detail": "Use a supported audio recording format"}


def test_transcription_rejects_empty_recording_before_contacting_provider(client):
    response = client.post("voice/transcribe", content=b"", headers={"Content-Type": "audio/webm"})
    assert response.status_code == 422
    assert response.json() == {"detail": "Recording is empty"}
