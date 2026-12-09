"""Structured quality report & degradation warning collector for video generation."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class QualityWarning:
    """Single visible degradation / fallback event recorded during generation."""

    code: str
    message: str
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "detail": dict(self.detail),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "QualityWarning":
        return cls(
            code=str(data.get("code") or "UNKNOWN"),
            message=str(data.get("message") or ""),
            detail=dict(data.get("detail") or {}) if isinstance(data.get("detail"), dict) else {},
        )


class QualityReport:
    """Collects degradation warnings and objective metrics across a full generation run."""

    def __init__(
        self,
        *,
        warnings: list[QualityWarning] | None = None,
        metrics: dict[str, Any] | None = None,
    ) -> None:
        self.warnings: list[QualityWarning] = list(warnings or [])
        self.metrics: dict[str, Any] = dict(metrics or {})

    def warn(
        self,
        code: str,
        message: str,
        detail: dict[str, Any] | None = None,
    ) -> QualityWarning:
        item = QualityWarning(
            code=str(code).strip().upper(),
            message=str(message).strip(),
            detail=dict(detail or {}),
        )
        self.warnings.append(item)
        return item

    def metric(self, name: str, value: Any) -> None:
        if name:
            self.metrics[str(name)] = value

    def merge(self, other: "QualityReport | dict[str, Any] | None") -> None:
        if other is None:
            return
        src = other if isinstance(other, QualityReport) else QualityReport.from_dict(other)
        self.warnings.extend(src.warnings)
        self.metrics.update(src.metrics)

    def to_dict(self) -> dict[str, Any]:
        return {
            "warning_count": len(self.warnings),
            "warnings": [w.to_dict() for w in self.warnings],
            "metrics": dict(self.metrics),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "QualityReport":
        if not isinstance(data, dict):
            return cls()
        raw_warnings = data.get("warnings") or []
        warnings = [
            QualityWarning.from_dict(w)
            for w in raw_warnings
            if isinstance(w, dict)
        ]
        metrics = dict(data.get("metrics") or {}) if isinstance(data.get("metrics"), dict) else {}
        return cls(warnings=warnings, metrics=metrics)

    def format_summary_line(self) -> str:
        """Return a concise single-line Chinese warning summary, or empty string when clean."""
        if not self.warnings:
            return ""
        parts = [f"{w.code}（{w.message}）" if w.message else w.code for w in self.warnings]
        return f"本次成片有 {len(self.warnings)} 项降级：" + "；".join(parts)

    format_feishu_line = format_summary_line

    def to_markdown(self, title: str = "成片质量报告") -> str:
        """Render a human-readable Markdown quality report."""
        lines = [f"# {title}", ""]
        lines.append("## 关键指标")
        lines.append("")
        if self.metrics:
            lines.append("| 指标 | 数值 |")
            lines.append("| --- | --- |")
            for k, v in self.metrics.items():
                lines.append(f"| `{k}` | {v} |")
        else:
            lines.append("暂无记录指标。")

        lines.append("")
        lines.append(f"## 降级告警（{len(self.warnings)} 项）")
        lines.append("")
        if not self.warnings:
            lines.append("本次生成无降级项。")
        else:
            for idx, w in enumerate(self.warnings, start=1):
                detail_str = f" — `{w.detail}`" if w.detail else ""
                lines.append(f"{idx}. **{w.code}**：{w.message}{detail_str}")
        lines.append("")
        return "\n".join(lines)
