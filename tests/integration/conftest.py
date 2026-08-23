from __future__ import annotations

from pathlib import Path

import pytest

from tests.support.loopback import install_loopback_egress_guard


@pytest.fixture(autouse=True)
def _integration_loopback_egress_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    install_loopback_egress_guard(monkeypatch)


@pytest.fixture()
def finite_video_source(tmp_path: Path) -> Path:
    cv2 = pytest.importorskip("cv2", reason="stock pipeline integration uses video fixtures")
    np = pytest.importorskip("numpy", reason="stock pipeline integration builds video frames")
    path = tmp_path / "three-frames.avi"
    writer = cv2.VideoWriter(
        str(path),
        cv2.VideoWriter_fourcc(*"MJPG"),
        4.0,
        (16, 16),
    )
    if not writer.isOpened():
        pytest.fail("OpenCV could not create the finite video fixture")
    try:
        for index in range(3):
            frame = np.full((16, 16, 3), index * 64, dtype=np.uint8)
            frame[:, index : index + 2, :] = 255 - index
            writer.write(frame)
    finally:
        writer.release()
    assert path.is_file()
    return path
