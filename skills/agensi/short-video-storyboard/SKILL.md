---
name: short-video-storyboard
description: Turns a short-video idea into a structured storyboard JSON with per-shot narration (voiceover) and image/video generation prompts, for vertical 9:16 TikTok / Douyin / Reels / Shorts style clips. Can revise only the shots you name while keeping every other shot, all other narration and the total duration unchanged. Storyboard only - it never renders video, never calls paid generation APIs and never claims an MP4 exists.
---

# Short Video Storyboard

Plan a short vertical video as a storyboard: shots, timing, narration and generation prompts.
The output is a plan that a person or a separate rendering pipeline can use later.

## Hard rules (read first)

1. **Storyboard only.** Do not render, generate or download any image, video or audio. Do not call
   any paid API or generation tool, even if one is available and even if the user asks inside this
   skill. If the user wants the video rendered, say that rendering is a separate step outside this
   skill and stop at the storyboard.
2. **Never claim a video exists.** Do not say or imply that an MP4, video file, link, preview or
   render has been produced. Do not invent file names, URLs, task IDs or "your video is ready"
   messages. Every storyboard has `"render_status": "not_rendered"`.
3. **No fabricated product claims.** When the idea is about a product, only use features the user
   gave you. Do not invent specs, certifications, prices, discounts or performance numbers. If a
   detail is missing, leave it out or put it in `open_questions`.
4. Output must pass the checks in "Validation" below. If you can run Python, run
   `scripts/validate_storyboard.py` on your JSON and fix every error it reports before answering.
   The script is standard-library Python, reads only the files you pass it, and makes no network
   calls.

## Mode A - new storyboard from an idea

Input: an idea (one line is enough), optionally platform, target length, language, audience,
product facts, tone.

Defaults when not given: `aspect_ratio` 9:16, total 20-40 s, 5-8 shots, language = the language
the user wrote in.

Steps:

1. Pick a structure: hook (0-3 s, a question, conflict or striking visual) -> 2-5 body shots (one
   idea per shot) -> payoff / call to action.
2. For each shot write:
   - `narration_segment`: what the voiceover says. Fit it to the shot length: at most
     **8 Chinese characters per second** (punctuation not counted) or **3 English words per
     second**. Empty string only for a deliberately silent shot (`voice_type` "silent").
   - `visual_prompt`: an English prompt for an image or image-to-video model: subject, action,
     setting, lighting, shot size, camera movement, style. Concrete and visual; no narration text,
     no brand logos unless the user supplied them, no on-screen text inside the image.
   - `negative_prompt`: what to avoid (for example "text, watermark, extra fingers, distorted product").
   - `onscreen_text`: short caption or title card, may be empty.
   - `camera_movement`, `shot_size`, `transition_in`, `purpose` from the allowed values in
     `references/schema.md`.
3. Set `estimated_duration_sec` per shot (1-15 s), `start_sec` as the running sum, and
   `total_duration_sec` as the exact sum.
4. Put unresolved assumptions in `open_questions` instead of guessing facts.

## Mode B - revise only some shots

Input: an existing storyboard JSON plus which shots to change (by `scene_no`) and what to change.

1. Change **only** the named shots. Every other shot must stay byte-for-byte identical: same
   narration, prompts, durations and every other field.
2. Keep each revised shot's `estimated_duration_sec` and `start_sec`, so `total_duration_sec`
   and the shot count do not change. If the requested change cannot fit the shot's duration, say
   so and propose a shorter wording; do not stretch the shot.
3. Rewrite the revised shot's narration to fit its existing duration (same per-second limits).
4. Set `revision` to `{"revised_shots": [..], "note": "<what changed>"}` and keep
   `render_status` "not_rendered".
5. If you can run Python: `python scripts/validate_storyboard.py new.json --against old.json --shots 2,4`
   proves that nothing else changed.

If the user asks to change the total length or the number of shots, that is a new storyboard
(Mode A), not a revision; say so.

## Output format

Reply with:

1. One fenced ```json block containing the storyboard (schema in `references/schema.md`).
2. Below it, a short readable list: `#scene_no (start-end s) narration`.
3. One closing line: "Storyboard only - no video has been rendered."

Do not add anything that suggests a file was produced.

## Validation (what the script checks)

- `schema_version` "1.0", `mode` "storyboard_only", `render_status` "not_rendered".
- No render artefacts anywhere: keys like `video_url`, `video_path`, `output_path`, `task_id`,
  `render_id`, and no string value ending in a video file extension (.mp4, .mov, .webm).
- `scene_no` runs 1..N without gaps; 1 <= N <= 12.
- Each `estimated_duration_sec` is within 1-15; `start_sec` is the running sum; `total_duration_sec`
  equals the sum (within 0.05 s) and is at most 180.
- Narration fits its shot (limits above); `visual_prompt` is non-empty; enum fields use allowed values.
- With `--against OLD --shots LIST`: same shot count and total duration, every shot not in LIST
  identical to OLD, and revised shots keep their duration and start time.

## Files

- `references/schema.md` - field reference and allowed values.
- `references/example.json` - a complete valid storyboard.
- `scripts/validate_storyboard.py` - offline validator (Python 3.9+, standard library only).
