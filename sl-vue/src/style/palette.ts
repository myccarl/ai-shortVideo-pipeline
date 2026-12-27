// 色名到 theme.css 里变量的对应。neutral、slate 是午夜蓝调的灰，blue 是海军蓝，gold 只做装饰，
// blush 专指人物，emerald / amber / rose 分别是完成、待处理、出错。
const SHADES = [50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950];
const v = (name: string) => `rgb(var(--${name}) / <alpha-value>)`;
const scale = (name: string) => Object.fromEntries(SHADES.map((s) => [s, v(`${name}-${s}`)])) as Record<number, string>;

const [neutral, slate, blue, emerald, amber, rose, blush, gold] = ["neutral", "slate", "blue", "emerald", "amber", "rose", "blush", "gold"].map(scale);

export const palette = {
  white: v("white"),
  ink: "#05080f", // 页面底色，比卡片更暗，不随深浅变化
  neutral, slate, blue, emerald, amber, rose, blush, gold,
  gray: neutral, stone: neutral,
  indigo: blue, sky: blue, cyan: blue, brand: blue,
  violet: blush, green: emerald, red: rose, orange: amber, yellow: amber,
};
