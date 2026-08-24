"""Audio block tests for the production runtime-backed block."""

from typing import Any, Mapping

from roboflow_livepeer_blocks.block import LivepeerAudioTranscribeV1


def test_block_returns_named_aggregate_fields():
    class Runtime:
        async def execute_capability(
            self, *_args: Any, **_kwargs: Any
        ) -> Mapping[str, Any]:
            return {
                "status": "completed",
                "data": {
                    "text": "hello world",
                    "chunks": [{"text": "hello world"}],
                },
                "usage": {},
                "events": [],
                "provider_metadata": {},
            }

    block = LivepeerAudioTranscribeV1(
        api_key="key",
        base_url="https://loc.cloudspe.com",
        livepeer_runtime=Runtime(),
    )

    result = block.run(audio_path="/tmp/audio.mp3")

    assert result["text"] == "hello world"
    assert result["chunks"] == [{"text": "hello world"}]
    assert result["result"]["status"] == "completed"
