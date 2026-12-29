import { mount } from "@vue/test-utils";
import { afterEach, beforeEach, expect, it } from "vitest";
import { setupLocale, txServer } from "@/i18n";
import { extractApiError } from "@/api/webApi";
import FilePicker from "@/components/FilePicker.vue";
import LocaleSwitch from "@/components/layout/LocaleSwitch.vue";
import UsageCharges from "@/components/UsageCharges.vue";

beforeEach(() => setupLocale("ru"));
afterEach(() => setupLocale("zh"));

it("labels the language switch and native file control in Russian, preserving the file name", async () => {
  expect(mount(LocaleSwitch).findAll("button").map(button => button.text()))
    .toEqual(["Китайский", "Английский", "Русский"]);
  const picker = mount(FilePicker, { attrs: { accept: ".wav" } });
  const file = picker.get("input");
  expect(file.attributes("accept")).toBe(".wav");
  expect(file.attributes("aria-label")).toBe("Выбрать файл");
  Object.defineProperty(file.element, "files", { value: [new File(["a"], "声音.wav")] });
  await file.trigger("change");
  expect(picker.text()).toContain("声音.wav");
  expect(picker.emitted("change")).toHaveLength(1);
});

it("shows Russian request failures without losing a specific server explanation", () => {
  const request = { isAxiosError: true, message: "Network Error", code: "ERR_NETWORK" };
  expect(extractApiError(request)).toContain("Нет связи");
  expect(extractApiError({ ...request, code: "ECONNABORTED" })).toContain("Время ожидания");
  const response = (status: number, detail: unknown) =>
    extractApiError({ isAxiosError: true, response: { status, data: { detail } } });
  expect(response(404, "storyboard for plan_id=MOCK001 not found")).toContain("не найдены");
  expect(response(404, "镜头不存在")).toBe("Кадр не найден");
  expect(response(409, { message: "clip A already has an active regenerate job" })).toMatch(/[а-я]/);
});

it("localizes system charge titles and experiment feedback, preserving project titles", () => {
  const charge = { ref_id: "", status: "settled", kind_label: "特效短片", amount_cny: 0, created_at: "" } as const;
  const w = mount(UsageCharges, { props: { charges: [
    { ...charge, kind: "effect", title: "推近眼神" },
    { ...charge, kind: "project", title: "海边小店" },
  ] } });
  expect(w.text()).toContain("海边小店");
  expect(w.text()).toContain("Крупный план глаз");
  expect(txServer("@镜头8 用这版")).toBe("@Кадр 8 Использовать эту версию");
  expect(txServer("Тест · B 相对 R 完播率 +4 个百分点，仅为观察关联")).toContain("на +4 п. п.");
});
