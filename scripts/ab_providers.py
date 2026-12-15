"""Round 2 Step 9: A/B compare video models on one fixed storyboard.

⚠️  Without --fake this calls paid APIs (text-to-image, video models, TTS, VL critic).
    --max-cost is required and the run is refused when the estimate exceeds it.

Every provider gets the SAME first frames, SAME character references, SAME voiceover
and SAME post-production (transitions + BGM + ducking + loudnorm), so the only thing
that differs is the video model.

Outputs (in --output-dir):
  <provider>[_r<n>].mp4   one final video per provider (and repeat)
  ab_report.json / .md    cost, wall time, failures/fallbacks, VL critic score, warnings
  ab_compare.html         side-by-side synced players + blind rating (names hidden until you reveal)

Usage:
  python scripts/ab_providers.py --fake --storyboard scripts/ab_storyboards/sample_3clips.json \
      --providers kling,kling4_flash,atlascloud --max-cost 1
  python scripts/ab_providers.py --storyboard scripts/ab_storyboards/sample_3clips.json \
      --providers kling,kling3,kling4_flash --max-cost 30
"""
from __future__ import annotations

import argparse
import asyncio
import html
import json
import os
import random
import shutil
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.settings import get_settings  # noqa: E402
from layers.L3_visual.providers import registry  # noqa: E402
from services.generation import cost as gen_cost  # noqa: E402


def load_storyboard(path: str) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    clips = data.get("clips") or []
    if not clips:
        raise SystemExit("分镜里没有 clips")
    for i, c in enumerate(clips):
        c.setdefault("clip_no", i + 1)
        c.setdefault("duration_sec", 5)
        c.setdefault("image_prompt", c.get("scene_summary", ""))
        c.setdefault("kling_prompt", c.get("scene_summary", ""))
    return data


def estimate(storyboard: dict[str, Any], providers: list[str], repeat: int) -> dict[str, Any]:
    cfg = get_settings()
    clips = storyboard["clips"]
    shared_frames = len(clips) * float(cfg.image_cost_cny) * max(1, int(cfg.first_frame_candidates or 1))
    narration = "".join(str(c.get("narration_segment") or "") for c in clips)
    shared_tts = len(narration) * float(cfg.tts_cost_cny_per_char)
    per_provider: dict[str, float] = {}
    for p in providers:
        video = sum(registry.estimate_cost(p, c["duration_sec"]) for c in clips)
        per_provider[p] = round((video + float(cfg.vl_critic_cost_cny)) * repeat, 2)
    total = round(shared_frames + shared_tts + sum(per_provider.values()), 2)
    return {
        "shared_first_frames": round(shared_frames, 2),
        "shared_tts": round(shared_tts, 4),
        "per_provider": per_provider,
        "total": total,
        "unverified_prices": [p for p in providers if not registry.get_capabilities(p).price_verified],
    }


async def _first_frames(storyboard: dict[str, Any], out: Path, fake: bool) -> list[str]:
    paths = []
    frames_dir = out / "first_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    for c in storyboard["clips"]:
        target = frames_dir / f"clip_{int(c['clip_no']):02d}.png"
        if fake:
            from services.generation import fakes

            fakes._synthesize_image(str(target), color_hex=fakes._PALETTE[(int(c["clip_no"]) - 1) % len(fakes._PALETTE)],
                                    label=f"A/B 首帧 #{c['clip_no']}", scene_hint=str(c.get("scene_summary", ""))[:24])
        else:
            from layers.L2_creative.character_manager import get_character
            from layers.L3_visual.text_to_image import generate_image

            char = get_character(storyboard.get("character") or "") if storyboard.get("character") else None
            ref = char.best_ref_path() if char else None
            await generate_image(prompt=c["image_prompt"], output_path=str(target),
                                 aspect_ratio=storyboard.get("aspect_ratio", "9:16"),
                                 character_ref_path=str(ref) if ref else None)
        paths.append(str(target))
    return paths


async def _character_refs(storyboard: dict[str, Any]) -> list[str]:
    key = storyboard.get("character")
    if not key:
        return []
    from layers.L2_creative.character_manager import get_character
    from services.characters import assets as char_assets

    char = get_character(key)
    if not char:
        return []
    try:
        return await char_assets.select_ref_images(char, 9)
    except Exception:  # noqa: BLE001
        return [str(char_assets.resolve_path(a["path"])) for a in char_assets.order_for_shot(char_assets.yaml_assets(char), 9)]


async def _shared_audio(storyboard: dict[str, Any], out: Path) -> tuple[str | None, str | None]:
    from layers.L4_audio import bgm as bgm_mod
    from layers.L4_audio import voiceover as voiceover_mod

    narration = "".join(str(c.get("narration_segment") or "") for c in storyboard["clips"])
    vo_path = out / "shared_voiceover.mp3"
    vo = None
    if narration:
        res = await voiceover_mod.synthesize_with_fallback(narration, str(vo_path))
        vo = str(res.audio_path)
    bgm = None
    try:
        match = await bgm_mod.analyze_mood(storyboard.get("title", "") + narration)
        bgm = str(match.file_path) if match.file_path else None
    except Exception:  # noqa: BLE001
        bgm = None
    return vo, bgm


async def run_provider(
    name: str, storyboard: dict[str, Any], frames: list[str], refs: list[str],
    vo: str | None, bgm: str | None, out: Path, tag: str,
) -> dict[str, Any]:
    from layers.L3_visual import image_to_video as i2v
    from layers.L4_audio import mixer
    from layers.L7_optimization import critic_engine

    work = out / f"work_{tag}"
    work.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    clip_paths, warnings, clip_info = [], [], []
    cost = 0.0
    failed = 0
    for c, frame in zip(storyboard["clips"], frames):
        clip_out = work / f"clip_{int(c['clip_no']):02d}.mp4"
        try:
            r = await registry.generate_video(
                image_path=frame, prompt=c["kling_prompt"], output_path=str(clip_out),
                duration_sec=int(c["duration_sec"]), aspect_ratio=storyboard.get("aspect_ratio", "9:16"),
                ref_image_paths=refs, provider=name,
            )
        except Exception as exc:  # noqa: BLE001
            failed += 1
            warnings.append({"code": "CLIP_FAILED", "message": f"第 {c['clip_no']} 段失败：{str(exc)[:160]}"})
            continue
        cost += float(r.cost_cny or 0)
        warnings += [{"code": code, "message": msg} for code, msg in r.provider_warnings]
        clip_info.append({"clip_no": c["clip_no"], "provider": r.provider, "duration": r.duration_sec,
                          "refs": r.ref_images_used, "audio": r.has_audio, "cost": round(r.cost_cny, 2)})
        clip_paths.append(str(clip_out))

    result: dict[str, Any] = {
        "provider": name, "tag": tag, "label": registry.get_capabilities(name).label,
        "clips": clip_info, "failed_clips": failed, "warnings": warnings,
        "cost_cny": round(cost, 2), "video": "", "vl_score": None,
    }
    if not clip_paths:
        result["wall_sec"] = round(time.monotonic() - started, 1)
        return result

    joined = work / "joined.mp4"
    await asyncio.to_thread(i2v.concat_with_transitions, clip_paths, None, str(joined))
    final = out / f"{tag}.mp4"
    if vo or bgm:
        await mixer.mix_simple(video_path=joined, output_path=final, voiceover_path=vo, bgm_path=bgm)
    else:
        shutil.copy2(joined, final)
    result["video"] = final.name
    try:
        vl = await asyncio.to_thread(critic_engine.score_video_with_vl, str(final))
        result["vl_score"] = vl.total
        cost += float(get_settings().vl_critic_cost_cny)
    except Exception as exc:  # noqa: BLE001
        warnings.append({"code": "VL_FAILED", "message": str(exc)[:160]})
    result["cost_cny"] = round(cost, 2)
    result["wall_sec"] = round(time.monotonic() - started, 1)
    return result


def write_reports(out: Path, storyboard: dict[str, Any], est: dict[str, Any], results: list[dict[str, Any]], fake: bool) -> None:
    report = {"storyboard": storyboard.get("title"), "fake": fake, "estimate": est, "results": results,
              "generated_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    (out / "ab_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [f"# 视频模型 A/B 对比：{storyboard.get('title', '')}", ""]
    if fake:
        lines += ["> ⚠️ 假管线模式：视频是 ffmpeg 合成的占位画面，费用是按单价估算的，**不代表真实画质**。", ""]
    lines += [f"- 预估总费用：¥{est['total']}（共享首帧 ¥{est['shared_first_frames']}，共享配音 ¥{est['shared_tts']}）"]
    if est["unverified_prices"]:
        lines += [f"- 单价未核实：{', '.join(est['unverified_prices'])}（以账单为准）"]
    lines += ["", "| 模型 | 成片 | 费用 | 耗时 | 失败段 | 视觉评审 | 告警 |", "| --- | --- | ---: | ---: | ---: | ---: | --- |"]
    for r in results:
        warn = "；".join(f"{w['code']}" for w in r["warnings"]) or "—"
        vl = "—" if r["vl_score"] is None else f"{r['vl_score']:.0f}"
        lines.append(f"| {r['label']} (`{r['tag']}`) | {r['video'] or '—'} | ¥{r['cost_cny']:.2f} | {r['wall_sec']}s | {r['failed_clips']} | {vl} | {warn} |")
    lines += ["", "打开 `ab_compare.html` 做盲评：先不看模型名打分，打完再点「揭晓」。", ""]
    (out / "ab_report.md").write_text("\n".join(lines), encoding="utf-8")

    playable = [r for r in results if r["video"]]
    rng = random.Random(int(time.time()))
    rng.shuffle(playable)
    letters = "ABCDEFGHIJ"
    cards, mapping = [], {}
    for i, r in enumerate(playable):
        letter = letters[i]
        mapping[letter] = f"{r['label']} · ¥{r['cost_cny']:.2f} · {r['wall_sec']}s"
        cards.append(
            f'<div class="card"><h2>{letter}</h2><video src="{html.escape(r["video"])}" controls playsinline preload="auto"></video>'
            f'<label>打分 <select data-k="{letter}">' + "".join(f"<option>{s}</option>" for s in range(1, 11)) +
            f'</select></label><div class="reveal" id="rv-{letter}"></div></div>'
        )
    page = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>A/B 盲评 · {html.escape(storyboard.get('title', ''))}</title>
<style>body{{font-family:system-ui,-apple-system,"PingFang SC",sans-serif;background:#0b1020;color:#e5e7eb;margin:24px}}
.row{{display:flex;gap:16px;flex-wrap:wrap}}.card{{background:#111827;border:1px solid #1f2937;border-radius:12px;padding:12px;width:300px}}
video{{width:100%;border-radius:8px;background:#000}}h2{{margin:0 0 8px}}button{{background:#4f46e5;color:#fff;border:0;border-radius:8px;padding:8px 14px;margin-right:8px;cursor:pointer}}
.reveal{{margin-top:8px;color:#fbbf24;font-size:13px}}label{{display:block;margin-top:8px;font-size:13px}}</style></head><body>
<h1>视频模型盲评：{html.escape(storyboard.get('title', ''))}</h1>
<p>{'⚠️ 假管线模式，画面是占位色块，只用来走通流程。' if fake else '同一分镜、同一首帧、同一配音和后期，只有视频模型不同。'}先打分，再揭晓。</p>
<p><button id="play">同步播放</button><button id="pause">暂停</button><button id="reveal">揭晓模型</button><button id="save">导出打分 JSON</button></p>
<div class="row">{''.join(cards)}</div>
<script>
const MAP={json.dumps(mapping, ensure_ascii=False)};
const vids=[...document.querySelectorAll('video')];
document.getElementById('play').onclick=()=>{{vids.forEach(v=>{{v.currentTime=0;v.play();}});}};
document.getElementById('pause').onclick=()=>vids.forEach(v=>v.pause());
const KEY='ab_scores_'+location.pathname;
const saved=JSON.parse(localStorage.getItem(KEY)||'{{}}');
document.querySelectorAll('select[data-k]').forEach(s=>{{if(saved[s.dataset.k])s.value=saved[s.dataset.k];
  s.onchange=()=>{{saved[s.dataset.k]=Number(s.value);localStorage.setItem(KEY,JSON.stringify(saved));}};}});
document.getElementById('reveal').onclick=()=>{{for(const k in MAP){{document.getElementById('rv-'+k).textContent=MAP[k];}}}};
document.getElementById('save').onclick=()=>{{const scores={{}};document.querySelectorAll('select[data-k]').forEach(s=>scores[s.dataset.k]={{score:Number(s.value),model:MAP[s.dataset.k]}});
  const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([JSON.stringify(scores,null,2)],{{type:'application/json'}}));a.download='ab_scores.json';a.click();}};
</script></body></html>"""
    (out / "ab_compare.html").write_text(page, encoding="utf-8")


async def main_async(args: argparse.Namespace) -> int:
    if args.fake:
        os.environ["WEB_FAKE_PIPELINE"] = "1"
        from services.generation.fakes import install_fake_pipeline

        install_fake_pipeline(force=True)
    storyboard = load_storyboard(args.storyboard)
    providers = [p.strip().lower() for p in args.providers.split(",") if p.strip()]
    for p in providers:
        registry.get_capabilities(p)  # raises on unknown names
    est = estimate(storyboard, providers, args.repeat)
    print(f"[ab] 预估总费用 ¥{est['total']}（上限 ¥{args.max_cost}）：{est['per_provider']}")
    if est["unverified_prices"]:
        print(f"[ab] 注意：{', '.join(est['unverified_prices'])} 的单价未核实，实际费用以账单为准")
    if est["total"] > args.max_cost:
        print(f"[ab] 预估 ¥{est['total']} 超过 --max-cost ¥{args.max_cost}，拒绝运行。")
        return 2
    if not args.fake:
        missing = [p for p in providers if not registry.is_available(p)]
        if missing:
            print(f"[ab] 这些模型没有配置密钥：{', '.join(missing)}，请先在 .env 配好或从 --providers 去掉。")
            return 3

    get_settings().video_provider_fallback = ""  # 对比时禁止回退，否则测的不是这个模型
    out = Path(args.output_dir or (Path(get_settings().output_dir) / f"ab_{time.strftime('%Y%m%d_%H%M%S')}")).resolve()
    out.mkdir(parents=True, exist_ok=True)
    frames = await _first_frames(storyboard, out, args.fake)
    refs = await _character_refs(storyboard)
    vo, bgm = await _shared_audio(storyboard, out)
    results = []
    for p in providers:
        for r in range(args.repeat):
            tag = p if args.repeat == 1 else f"{p}_r{r + 1}"
            print(f"[ab] 生成 {tag} ...")
            results.append(await run_provider(p, storyboard, frames, refs, vo, bgm, out, tag))
    write_reports(out, storyboard, est, results, args.fake)
    print(f"[ab] 完成：{out / 'ab_report.md'}")
    print(f"[ab] 盲评页面：{out / 'ab_compare.html'}")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description="同一分镜在多个视频模型上的 A/B 对比（非 --fake 会产生真实费用）")
    ap.add_argument("--storyboard", required=True, help="分镜 JSON，示例见 scripts/ab_storyboards/")
    ap.add_argument("--providers", required=True, help="逗号分隔，如 kling,kling3,kling4_flash,atlascloud")
    ap.add_argument("--max-cost", type=float, required=True, help="预估总费用上限（元），超出拒绝运行；必填")
    ap.add_argument("--repeat", type=int, default=1, help="每个模型重复次数（看稳定性）")
    ap.add_argument("--fake", action="store_true", help="假管线：不调用任何付费接口")
    ap.add_argument("--output-dir", default="", help="输出目录，默认 output/ab_<时间>")
    args = ap.parse_args()
    raise SystemExit(asyncio.run(main_async(args)))


if __name__ == "__main__":
    main()
