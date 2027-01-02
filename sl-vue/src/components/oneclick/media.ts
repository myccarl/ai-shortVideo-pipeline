const assets = import.meta.glob<string>([
  "@/assets/wall/{window,cup,kettle,pour,terrace,close-up,night-phone}.{webp,mp4}",
  "@/assets/effects/{rain_window,first_snow,golden_hour,morning_fog,old_film,neon}.{webp,mp4}",
], { eager: true, query: "?url", import: "default" });

export const mediaKeys = ["window", "cup", "terrace", "pour", "rain_window", "close-up", "night-phone",
  "kettle", "first_snow", "golden_hour", "morning_fog", "old_film", "neon"];

const clips = new Map(mediaKeys.map(key => {
  const path = Object.keys(assets).find(name => name.endsWith(`/${key}.webp`))!;
  return [key, { image: assets[path], clip: assets[path.replace(/\.webp$/, ".mp4")] }];
}));

export function footage(key: string) {
  return clips.get(key) ?? clips.get(mediaKeys[0])!;
}
