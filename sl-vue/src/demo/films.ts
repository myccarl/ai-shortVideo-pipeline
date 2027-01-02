import { locale } from "@/i18n";
import type { WebProjectDetail, WebProjectSummary, WebShot } from "@/types/web";

// Times are edit points in the published cuts. Each section has a storyboard still and a playable edit.
export const local = (zh: string, en: string, ru: string) => ({ zh, en, ru })[locale];
type Section = [start: number, direction: string, dialogue?: string];
interface Film {
  id: string;
  title: string;
  theme: string;
  edit: string;
  boards: number;
  sections: Section[];
}

export function films(): Film[] {
  const l = local;
  return [
    {
      id: "undo", boards: 2,
      title: l("撤销现实", "Undo Reality", "Отменить реальность"),
      theme: l("如果现实也能像视频一样剪辑？", "What if you could edit reality like a video?", "А если бы жизнь можно было монтировать как видео?"),
      edit: l("让每个快捷键都改变办公室。用杯子落桌的声音打节拍，到太空时抽掉鼓点，最后把叹气声倒放。", "Every shortcut changes the office. Cups keep the beat until the drums drop out in orbit. The sigh plays backwards.", "Каждая клавиша меняет офис. Чашки отбивают ритм. На орбите барабаны смолкают, а вздох звучит задом наперёд."),
      sections: [
        [0,l("低机位拍文件砸上桌，等男主抬头，老板才开口。","Shoot from desk level. The files land before the boss speaks.","Стопка папок падает на стол. Герой поднимает глаза, и босс начинает говорить."),l("下班前给我。","I need it by six.","Жду к шести.")],
        [2.5,l("推近工作台首页，逐字打出那个念头。","Push in on the studio as the idea is typed.","Приближаемся к экрану студии. На нём появляется идея.")],
        [5,l("越肩看老板，粉色选框贴住西装。","Frame the boss in pink over the editor’s shoulder.","Вид из-за плеча. Розовая рамка выделяет босса.")],
        [6.5,l("倒放粒子镜头，合成空办公室，让老板彻底消失。","Reverse the particle shot and blend in the empty office.","Пускаем частицы в обратную сторону и подставляем пустой офис.")],
        [8.5,l("把空桌和满桌叠在一起。每按一次粘贴，就多出一排杯子。","Composite the empty and full desks. Paste in rows of mugs on the beat.","Совмещаем пустой и полный стол. В ритм добавляем ряды кружек.")],
        [11,l("拖动时间线，让夕阳在百叶窗后落下。","Drag the playhead to pull night across the blinds.","Тянем ползунок, за жалюзи наступает ночь.")],
        [13.5,l("沿画布连线推近成片节点，点开预览。","Follow the canvas connections into the final preview.","По связям на холсте приближаемся к готовому ролику.")],
        [15.5,l("预览铺满画面，拉远看整间办公室绕地球漂浮。","Fill the screen, then pull back to reveal the office in orbit.","Превью занимает весь экран. Камера отъезжает, офис на орбите.")],
        [19,l("切近景，咖啡凝成小球，只留一声叹息。","Cut close on the coffee droplets. Let the editor breathe.","Крупный план капель кофе. Слышен вздох.")],
        [21.5,l("红领带飘进画面。按下 Ctrl + Z，十帧倒回现实。","A red tie drifts in. Ctrl + Z rewinds ten frames to reality.","В кадре красный галстук. Ctrl + Z возвращает нас в офис за десять кадров.")],
        [23,l("硬切回工位，让两个人先对视两秒。","Cut back to the desk. Hold two seconds of eye contact.","Резкая склейка. Две секунды они смотрят друг на друга."),l("还有五分钟。","Five minutes left.","Осталось пять минут.")],
        [27,l("手写标志从网点里弹出，回车声收尾。","Pop the lettering out of halftone dots. End on Enter.","Логотип появляется из растровых точек. В финале звучит Enter.")],
      ],
    },
    {
      id: "cut", boards: 5,
      title: l("还是第一版", "The First Cut", "Первый вариант"),
      theme: l("一句「再来一版」，把剪辑室变成了赛道。","One little revision turns the edit suite into a racetrack.","Одна правка превращает монтажную в гоночную трассу."),
      edit: l("把催改声剪进节拍，红灯、转速表和版本号越切越快。第 19 秒突然安静，只留鼠标在画布上移动。","Cut the client’s notes into the beat. Lights, revs and version numbers accelerate. At 19 seconds, cut to silence and a cursor.","Встраиваем правки в ритм. Огни, тахометр и номера версий мелькают всё быстрее. На 19-й секунде тишина. Движется только курсор."),
      sections: [
        [0,l("用红绿灯光定下夜班色调。远景切到举杯的剪辑师。","Set the night shift in red and teal. Cut in as the editor lifts his cup.","Красный и бирюзовый свет ночной смены. Монтажёр поднимает чашку."),l("挺好的。","Looks good.","Красиво.")],
        [3,l("贴近镜片，用倒影里的时间线打断笑容。","Push into the timeline reflected in his glasses.","Приближаем отражение монтажной шкалы в очках."),l("能再来一版吗？","Can we try another cut?","А можно ещё вариант?")],
        [4.75,l("用打字机吐出的长纸带表现改不完的意见。","A typewriter spills an endless roll of revisions.","Пишущая машинка выдаёт бесконечную ленту правок.")],
        [6.167,l("准备灯逐盏亮起，车灯过曝，白闪切回眼睛。","Light the starting grid, then flash white into the eye close-up.","Зажигаем огни старта. Вспышка фар сменяется крупным планом глаз.")],
        [8.5,l("时钟指针接转速表，再切湿地上打滑的车轮。","Match the clock hand to the tachometer, then cut to wheelspin.","Стрелка часов превращается в тахометр. Колесо буксует на мокрой дороге.")],
        [10.2,l("把催改的字塞进滚轮，接上不断跳动的版本号。","Spin the feedback on reels, then race through version numbers.","Прокручиваем правки на барабанах, затем ускоряем счётчик версий.")],
        [12,l("让文件把人卷进漩涡，终版窗口开始遮住画面。","Files swallow the editor. Final exports crowd the screen.","Бумаги затягивают героя в водоворот. Экран заполняют финальные версии.")],
        [15,l("咖啡、鼠标和眼睛交叉快切，在按键声上刹住。","Intercut coffee, cursor and eyes. Stop dead on a click.","Кофе, курсор, глаза. Щелчок резко обрывает монтаж.")],
        [19,l("留出安静的三秒，沿画布连线进入赛车预览。","Hold three quiet seconds. Follow the canvas into the car preview.","Три секунды тишины. По связям холста переходим к заезду.")],
        [22.25,l("低机位起步，轮胎甩水，出隧道后切山路大全景。","Start low on the wet tyres. Leave the tunnel for a wide mountain road.","Снимаем брызги из-под колёс. За тоннелем открывается горная дорога.")],
        [25.75,l("切回端着杯子的剪辑师，等客户说完。","Return to the editor holding his cup. Wait for the verdict.","Снова монтажёр с чашкой. Ждём вердикта."),l("还是用第一版吧。","Actually, use the first one.","Знаете, первый вариант был лучше.")],
        [27.75,l("光标退回第一版，远处的尾灯带出片名标志。","Select the first cut. Fade the brand in over the tail lights.","Выбираем первый вариант. Над задними огнями появляется логотип.")],
      ],
    },
  ];
}

function localizedFilmId(id: string) {
  return id === "undo" && locale !== "zh" ? `undo-${locale}` : id;
}

export function filmBoard(id: string, page: number): string {
  return `media/films/${localizedFilmId(id)}-board${page}.jpg`;
}

export function filmProject(film: Film): WebProjectDetail {
  const { id, title, theme, sections } = film;
  const date = id === "undo" ? "2027-01-01" : "2026-12-31";
  const cover_url = `media/films/${id}-cover.jpg`;
  const prefix = localizedFilmId(id);
  const url = id === "undo" ? `media/films/${prefix}.mp4` : `media/promo-${locale}.mp4`;
  const shots: WebShot[] = sections.map(([start, scene, line = ""], index) => {
    const no = index + 1;
    const clip_id = id + no;
    // Undo shares the silent visuals. Localize dialogue, screen captures and end card.
    const screen = [2, 7, 12].includes(no);
    const still = screen ? prefix : id;
    const clip = id === "cut" ? `cut-${locale}` : (screen || no === 1 || no === 11) ? prefix : id;
    return {
      index, clip_id, clip_no: no, status: "locked", editable: false, dirty_reason: "", regen_count: 0,
      scene_summary: scene, image_prompt: scene, kling_prompt: scene, narration_segment: line, narration_limit: 0,
      duration_sec: +((sections[no]?.[0] ?? 30) - start).toFixed(3), estimated_cost_cny: 0,
      first_frame_url: `media/films/${still}${no}.jpg`, preview_asset_id: clip_id, preview_url: `media/films/${clip}${no}.mp4`,
    };
  });
  return {
    id, title, theme, cover_url, cover_asset_id: id, last_video_id: id, mode: "creative", status: "completed",
    conversation_id: id, storyboard_id: null, created_at: date, updated_at: date, error: "",
    preferences: { style_name: "demo-film", character_key: "", skill_id: "" },
    shots, events: [], current_review_index: null, cost: { estimated_total_cny: 0, spent_cny: 0 },
    selected_choice: 1, plans: [{
      choice: 1, angle: theme, clip_count: shots.length, total_duration_sec: 30, quality: "standard",
      quality_reason: "", narration_summary: film.edit, estimated_cost_cny: 0,
      clips: shots.map(({ clip_no, duration_sec, scene_summary, narration_segment }) =>
        ({ clip_no, duration_sec, scene_summary, narration_segment })),
    }],
    final_video: {
      title, video_id: id, asset_id: id, url, download_url: url, cover_url, cover_asset_id: id, tags: [],
      quality_score: null, final_score: null, pending_score: false,
    },
  };
}

export function addFilms(data: Record<string, unknown>) {
  const key = "GET /api/v1/web/projects";
  const list = data[key] as { items: WebProjectSummary[] };
  const projects = films().map(filmProject);
  for (const project of projects) data[key + "/" + project.id] = project;
  list.items.unshift(...projects);
}
