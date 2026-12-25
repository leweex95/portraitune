"""Local OpenCV face embeddings with explicit unavailable and review states."""

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal

import cv2
import numpy as np

from .images import ImageValidationError, inspect_image


class IdentityEvidenceStatus(StrEnum):
    MATCH = "match"
    DRIFT = "drift"
    MODEL_UNAVAILABLE = "model_unavailable"
    NO_FACE = "no_face"
    MULTIPLE_FACES = "multiple_faces"
    UNRELIABLE = "unreliable"
    ERROR = "error"


@dataclass(frozen=True)
class IdentityEvidence:
    status: IdentityEvidenceStatus
    original_face_count: int | None
    candidate_face_count: int | None
    similarity: float | None
    threshold: float
    threshold_status: Literal["provisional", "calibrated"] = "provisional"


class LocalFaceEmbedder:
    """Uses user-provided YuNet and SFace ONNX files; never downloads models."""

    detector_name = "YuNet"
    recognizer_name = "SFace"
    DETECTOR_FILENAME = "face_detection_yunet_2023mar.onnx"
    RECOGNIZER_FILENAME = "face_recognition_sface_2021dec.onnx"

    def __init__(self, data_root: Path, threshold: float = 0.363):
        if not 0 <= threshold <= 1:
            raise ValueError("identity threshold must be between zero and one")
        self.data_root = data_root.expanduser().resolve()
        self.threshold = threshold
        self.detector: cv2.FaceDetectorYN | None = None
        self.recognizer: cv2.FaceRecognizerSF | None = None
        self.load_status = "model_unavailable"
        models = self.data_root / "models"
        detector_path = models / self.DETECTOR_FILENAME
        recognizer_path = models / self.RECOGNIZER_FILENAME
        if not self._trusted_model_path(models, detector_path):
            return
        if not self._trusted_model_path(models, recognizer_path):
            return
        try:
            self.detector = cv2.FaceDetectorYN.create(
                str(detector_path), "", (320, 320), 0.9, 0.3, 5000
            )
            self.recognizer = cv2.FaceRecognizerSF.create(str(recognizer_path), "")
            self.load_status = "available"
        except cv2.error:
            self.detector = None
            self.recognizer = None
            self.load_status = "model_load_failed"

    def compare(self, original: bytes, candidate: bytes) -> IdentityEvidence:
        if not self.detector or not self.recognizer:
            return self._result(IdentityEvidenceStatus.MODEL_UNAVAILABLE)
        try:
            original_face, original_count, original_status = self._face(original)
            candidate_face, candidate_count, candidate_status = self._face(candidate)
        except (cv2.error, ImageValidationError, ValueError):
            return self._result(IdentityEvidenceStatus.ERROR)
        if original_status != IdentityEvidenceStatus.MATCH:
            return self._result(original_status, original_count, candidate_count)
        if candidate_status != IdentityEvidenceStatus.MATCH:
            return self._result(candidate_status, original_count, candidate_count)
        assert original_face is not None and candidate_face is not None
        try:
            left = self.recognizer.feature(original_face)
            right = self.recognizer.feature(candidate_face)
            similarity = float(self.recognizer.match(
                left, right, cv2.FaceRecognizerSF_FR_COSINE
            ))
        except cv2.error:
            return self._result(
                IdentityEvidenceStatus.ERROR, original_count, candidate_count
            )
        if not np.isfinite(similarity):
            return self._result(
                IdentityEvidenceStatus.UNRELIABLE, original_count, candidate_count
            )
        status = (
            IdentityEvidenceStatus.MATCH
            if similarity >= self.threshold
            else IdentityEvidenceStatus.DRIFT
        )
        return self._result(status, original_count, candidate_count, similarity)

    def _face(self, data: bytes):
        detector = self.detector
        recognizer = self.recognizer
        if detector is None or recognizer is None:
            return None, None, IdentityEvidenceStatus.MODEL_UNAVAILABLE
        inspect_image(data)
        image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            return None, None, IdentityEvidenceStatus.ERROR
        detector.setInputSize((image.shape[1], image.shape[0]))
        _, faces = detector.detect(image)
        count = 0 if faces is None else len(faces)
        if count == 0:
            return None, count, IdentityEvidenceStatus.NO_FACE
        if count != 1:
            return None, count, IdentityEvidenceStatus.MULTIPLE_FACES
        if float(faces[0][14]) < 0.9:
            return None, count, IdentityEvidenceStatus.UNRELIABLE
        return recognizer.alignCrop(image, faces[0]), count, IdentityEvidenceStatus.MATCH

    @staticmethod
    def _trusted_model_path(models: Path, path: Path) -> bool:
        if models.is_symlink() or path.is_symlink() or not path.is_file():
            return False
        try:
            models.resolve().relative_to(models.parent.resolve())
            path.resolve().relative_to(models.resolve())
        except ValueError:
            return False
        return True

    def _result(
        self,
        status: IdentityEvidenceStatus,
        original_count: int | None = None,
        candidate_count: int | None = None,
        similarity: float | None = None,
    ) -> IdentityEvidence:
        return IdentityEvidence(
            status, original_count, candidate_count, similarity, self.threshold
        )
