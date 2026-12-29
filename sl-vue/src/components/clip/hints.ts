import { tx, txServer } from "@/i18n";

export function reviewHints() {
  return [
    { key: "closer_shot", label: tx("人物近"), group: tx("镜头") },
    { key: "wider_shot", label: tx("镜头远"), group: tx("镜头") },
    { key: "more_realistic", label: tx("更真实"), group: tx("风格") },
    { key: "more_dramatic", label: tx("更戏剧"), group: tx("风格") },
    { key: "no_text", label: tx("不要文字"), group: tx("约束") },
    { key: "brighter", label: tx("亮一点"), group: tx("光线") },
    { key: "darker", label: tx("暗一点"), group: tx("光线") },
    { key: "warmer_tone", label: tx("暖色调"), group: tx("光线") },
    { key: "cooler_tone", label: tx("冷色调"), group: tx("光线") },
    { key: "more_motion", label: tx("更动态"), group: tx("运动") },
    { key: "static_shot", label: tx("固定镜头"), group: tx("运动") },
    { key: "different_character", label: tx("换主角"), group: tx("高级") },
    { key: "different_scene", label: tx("换场景"), group: tx("高级") },
  ];
}

export function hintLabel(key: string) {
  return reviewHints().find((h) => h.key === key)?.label ?? txServer(key);
}
