"""Optional webcam capture and recording controller for LEX.

Camera is opened only after the user clicks Start Camera. No streaming or upload
happens automatically; a still image is only sent to Groq when Analyze Snapshot
is explicitly selected.
"""
from __future__ import annotations

from pathlib import Path
from datetime import datetime
from typing import Optional

try:
    import cv2
except Exception:  # OpenCV is an optional feature
    cv2 = None


class WebcamController:
    def __init__(self, save_dir: Path):
        self.save_dir = Path(save_dir)
        self.capture = None
        self.writer = None
        self.recording = False
        self.paused = False
        self.last_snapshot: Optional[Path] = None
        self.last_error = ""

    @property
    def available(self) -> bool:
        return cv2 is not None

    @property
    def active(self) -> bool:
        return self.capture is not None and self.capture.isOpened()

    def start(self, camera_index: int = 0) -> bool:
        if cv2 is None:
            self.last_error = "OpenCV is not installed. Run: python -m pip install opencv-python"
            return False
        if self.active:
            return True
        try:
            cap = cv2.VideoCapture(camera_index, cv2.CAP_DSHOW if hasattr(cv2, "CAP_DSHOW") else 0)
            if not cap.isOpened():
                cap.release()
                self.last_error = "No camera could be opened. Check Windows camera permissions."
                return False
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 960)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 540)
            self.capture = cap
            self.last_error = ""
            return True
        except Exception as exc:
            self.last_error = str(exc)
            return False

    def read(self):
        if not self.active:
            return None
        ok, frame = self.capture.read()
        if not ok:
            self.last_error = "Camera frame could not be read."
            return None
        if self.recording and not self.paused and self.writer is not None:
            self.writer.write(frame)
        return frame

    def snapshot(self) -> Optional[Path]:
        frame = self.read()
        if frame is None:
            return None
        self.save_dir.mkdir(parents=True, exist_ok=True)
        target = self.save_dir / f"LEX_snapshot_{datetime.now():%Y%m%d_%H%M%S}.jpg"
        if cv2.imwrite(str(target), frame):
            self.last_snapshot = target
            return target
        self.last_error = "Could not save the snapshot."
        return None

    def start_recording(self) -> Optional[Path]:
        if not self.active:
            self.last_error = "Start the webcam before recording."
            return None
        if self.recording:
            return None
        frame = self.read()
        if frame is None:
            return None
        h, w = frame.shape[:2]
        self.save_dir.mkdir(parents=True, exist_ok=True)
        target = self.save_dir / f"LEX_recording_{datetime.now():%Y%m%d_%H%M%S}.mp4"
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        writer = cv2.VideoWriter(str(target), fourcc, 20.0, (w, h))
        if not writer.isOpened():
            writer.release()
            self.last_error = "Could not initialize video recording on this computer."
            return None
        self.writer = writer
        self.writer.write(frame)
        self.recording = True
        self.paused = False
        return target

    def toggle_pause(self) -> bool:
        if not self.recording:
            return False
        self.paused = not self.paused
        return self.paused

    def stop_recording(self) -> None:
        if self.writer is not None:
            self.writer.release()
        self.writer = None
        self.recording = False
        self.paused = False

    def stop(self) -> None:
        self.stop_recording()
        if self.capture is not None:
            self.capture.release()
        self.capture = None

