# Storyboard schema (v1.0)

```json
{
  "schema_version": "1.0",
  "mode": "storyboard_only",
  "render_status": "not_rendered",
  "title": "string, <= 60 chars",
  "idea": "the user's idea, restated in one sentence",
  "language": "zh | en | other BCP-47 code",
  "aspect_ratio": "9:16 | 16:9 | 1:1 | 4:5 | 3:4",
  "target_platform": "string, e.g. douyin, tiktok, reels, shorts, generic",
  "total_duration_sec": 24.0,
  "shots": [
    {
      "scene_no": 1,
      "purpose": "hook | context | demo | detail | proof | emotion | transition | payoff | cta",
      "start_sec": 0.0,
      "estimated_duration_sec": 3.0,
      "voice_type": "narration | dialogue | silent",
      "narration_segment": "voiceover text for this shot",
      "onscreen_text": "short caption or empty string",
      "visual_prompt": "English prompt for an image / image-to-video model",
      "negative_prompt": "things to avoid, may be empty",
      "shot_size": "extreme_close_up | close_up | medium | full | wide",
      "camera_movement": "static | push_in | pull_out | pan_left | pan_right | tilt_up | tilt_down | orbit | handheld | tracking",
      "transition_in": "cut | fade | dissolve | whip | match_cut | none"
    }
  ],
  "open_questions": ["facts that were missing and were not invented"],
  "revision": {"revised_shots": [2], "note": "what changed"}
}
```

Required top-level keys: `schema_version`, `mode`, `render_status`, `title`, `language`,
`aspect_ratio`, `total_duration_sec`, `shots`. `open_questions` and `revision` are optional
(`revision` only after Mode B).

Required shot keys: every key shown in the shot object above.

Timing rules:

- `estimated_duration_sec` is 1-15 s per shot; `total_duration_sec` <= 180 s; 1-12 shots.
- `start_sec` of shot 1 is 0; each next `start_sec` = previous `start_sec` + previous duration.
- Narration limit per shot: Chinese / Japanese text <= 8 characters per second (punctuation and
  spaces not counted, rounded up, minimum 4); other languages <= 3 words per second (minimum 3).

Never include render outputs: no `video_url`, `video_path`, `output_path`, `file`, `task_id`,
`render_id`, `mp4` keys, and no values ending in `.mp4`, `.mov`, `.webm`, `.m4v`.
