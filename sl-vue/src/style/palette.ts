// 全站唯一的一套颜色。写法仍是 Tailwind 的 neutral / blue / amber…，数值换成了自己的：
// neutral、slate 是午夜蓝调的灰，blue 是海军蓝，gold 只做装饰细线，blush 专指人物，
// emerald / amber / rose 分别是完成、待处理、出错。
const neutral = { 50: "#f8f7f8", 100: "#f0eff1", 200: "#e2e1e5", 300: "#c8c9d1", 400: "#6d7586", 500: "#596274", 600: "#434c60", 700: "#2f394e", 800: "#1b2540", 900: "#0c1730", 950: "#070e20" };
const slate = { 50: "#f7f8fa", 100: "#eef0f5", 200: "#dde1eb", 300: "#c3cadb", 400: "#9da8c0", 500: "#8692ae", 600: "#4a587b", 700: "#2c3a5e", 800: "#1a2747", 900: "#0c1730", 950: "#070e20" };
const blue = { 50: "#f2f5f9", 100: "#e2e8f2", 200: "#c6d1e3", 300: "#9cafcc", 400: "#6480ac", 500: "#3d5c8f", 600: "#24427a", 700: "#16305f", 800: "#102449", 900: "#0c1730", 950: "#070e20" };
const emerald = { 50: "#eff5f2", 100: "#dce9e3", 200: "#bed6cb", 300: "#93b8a8", 400: "#5e9180", 500: "#3b7664", 600: "#285f4f", 700: "#1e4b3e", 800: "#173b31", 900: "#112c25", 950: "#0b1d18" };
const amber = { 50: "#fcf5ed", 100: "#f7e9d8", 200: "#ecd0b0", 300: "#dcae7e", 400: "#c98d4e", 500: "#b8722e", 600: "#985a20", 700: "#7d4818", 800: "#633814", 900: "#4b2a0f", 950: "#2f1a09" };
const rose = { 50: "#fbf1f3", 100: "#f5dfe4", 200: "#e9c0c9", 300: "#d993a3", 400: "#c4637a", 500: "#ae4059", 600: "#942c46", 700: "#781f36", 800: "#5f172a", 900: "#480f1f", 950: "#2d0813" };
const blush = { 50: "#faf4f5", 100: "#f4e6e9", 200: "#e6cbd1", 300: "#d3a6b0", 400: "#bd8292", 500: "#a96a7c", 600: "#925468", 700: "#764051", 800: "#5b303e", 900: "#41222c", 950: "#28141b" };
const gold = { 50: "#fbf8f1", 100: "#f4ecda", 200: "#e7d7b3", 300: "#d6bd88", 400: "#c3a266", 500: "#ae8a4c", 600: "#92713a", 700: "#75592d", 800: "#594322", 900: "#3d2e17", 950: "#251b0d" };

export const palette = {
  pearl: "#f5f4f5",
  neutral, slate, blue, emerald, amber, rose, blush, gold,
  gray: neutral, stone: neutral,
  indigo: blue, sky: blue, cyan: blue, brand: blue,
  violet: blush, green: emerald, red: rose, orange: amber, yellow: amber,
};
