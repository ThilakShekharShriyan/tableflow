// Pure timing and validation helpers. Used by the film itself and by the
// scripts in ../scripts (Node runs this file directly, so keep it free of
// imports that need a bundler and of non-erasable TypeScript syntax).
import type {FilmManifest, Scene} from './types.ts';

export const WIDTH = 1920;
export const HEIGHT = 1080;

export type TimelineScene = {
  index: number;
  number: number;
  type: string;
  section: string;
  caption: string;
  startFrame: number;
  frames: number;
  startSeconds: number;
  seconds: number;
};

export type Timeline = {
  fps: number;
  transitionFrames: number;
  transitionType: 'fade' | 'slide' | 'none';
  scenes: TimelineScene[];
  totalFrames: number;
  totalSeconds: number;
};

const SCENE_TYPES = [
  'title',
  'statement',
  'capture',
  'split',
  'floor',
  'diagram',
  'compare',
  'stats',
  'checklist',
  'end',
];

export function sceneCaption(scene: Scene): string {
  const s = scene as Record<string, any>;
  if (typeof s.caption === 'string' && s.caption) return s.caption;
  if (scene.type === 'title' || scene.type === 'end') return s.product ?? '';
  if (scene.type === 'statement') return (s.lines ?? []).join(' / ');
  if (typeof s.title === 'string' && s.title) return s.title;
  if (scene.type === 'diagram') return (s.steps ?? [])[0] ?? '';
  return '';
}

/** File names of every capture the manifest refers to, in order, without repeats. */
export function captureFiles(film: FilmManifest): string[] {
  const out: string[] = [];
  const add = (f: unknown) => {
    if (typeof f === 'string' && f && !out.includes(f)) out.push(f);
  };
  for (const scene of film.scenes ?? []) {
    if (scene.type === 'capture') add(scene.file);
    if (scene.type === 'split') {
      add(scene.left?.file);
      add(scene.right?.file);
    }
  }
  return out;
}

export function validateFilm(film: FilmManifest): string[] {
  const errors: string[] = [];
  if (!film || !Array.isArray(film.scenes) || film.scenes.length === 0) {
    return ['film.json needs a non-empty "scenes" list.'];
  }
  film.scenes.forEach((scene, i) => {
    const where = `Scene ${i + 1} (${scene?.type ?? 'no type'})`;
    const s = scene as Record<string, any>;
    if (!SCENE_TYPES.includes(s.type)) {
      errors.push(`${where}: "type" must be one of ${SCENE_TYPES.join(', ')}.`);
      return;
    }
    if (typeof s.duration !== 'number' || !(s.duration >= 1)) {
      errors.push(`${where}: "duration" must be a number of seconds, at least 1.`);
    }
    const need = (cond: unknown, msg: string) => {
      if (!cond) errors.push(`${where}: ${msg}`);
    };
    if (s.type === 'title') need(s.product && s.tagline, 'needs "product" and "tagline".');
    if (s.type === 'statement')
      need(Array.isArray(s.lines) && s.lines.length >= 1 && s.lines.length <= 2, '"lines" must hold one or two sentences.');
    if (s.type === 'capture') need(typeof s.file === 'string' && s.file, 'needs "file".');
    if (s.type === 'split')
      need(s.left?.file && s.right?.file, 'needs "left.file" and "right.file".');
    if (s.type === 'floor')
      need(Array.isArray(s.tables) && s.tables.length >= 1 && s.tables.length <= 12, '"tables" must hold 1 to 12 tables.');
    if (s.type === 'diagram') {
      need(Array.isArray(s.boxes) && s.boxes.length >= 1 && s.boxes.length <= 8, '"boxes" must hold 1 to 8 boxes.');
      need(Array.isArray(s.steps) && s.steps.length >= 1, '"steps" needs at least one caption.');
      const ids = (s.boxes ?? []).map((b: any) => b.id);
      for (const a of s.arrows ?? []) {
        need(ids.includes(a.from) && ids.includes(a.to), `arrow ${a.from} -> ${a.to} refers to a box id that does not exist.`);
      }
    }
    if (s.type === 'compare') {
      need(Array.isArray(s.columns) && s.columns.length >= 2 && s.columns.length <= 4, '"columns" must hold 2 to 4 headings.');
      need(Array.isArray(s.rows) && s.rows.length >= 1 && s.rows.length <= 5, '"rows" must hold 1 to 5 rows.');
    }
    if (s.type === 'stats')
      need(Array.isArray(s.items) && s.items.length >= 1 && s.items.length <= 4, '"items" must hold 1 to 4 numbers.');
    if (s.type === 'checklist')
      need(Array.isArray(s.items) && s.items.length >= 1 && s.items.length <= 7, '"items" must hold 1 to 7 entries.');
    if (s.type === 'end') need(s.product, 'needs "product".');
    if (s.say != null) {
      if (!Array.isArray(s.say) || s.say.length < 1) {
        errors.push(`${where}: "say" must be a list of {at, text}.`);
      } else {
        let prev = -1;
        s.say.forEach((cue: {at?: number; text?: string}, n: number) => {
          if (typeof cue?.text !== 'string' || !cue.text.trim()) {
            errors.push(`${where}: say line ${n + 1} needs text.`);
          }
          if (typeof cue?.at !== 'number' || cue.at < 0 || cue.at >= s.duration) {
            errors.push(`${where}: say line ${n + 1} "at" must fall inside the scene.`);
          } else if (cue.at < prev) {
            errors.push(`${where}: say lines must be in time order.`);
          } else {
            prev = cue.at;
          }
        });
      }
    }
  });
  return errors;
}

/**
 * Scene N starts at the sum of the durations before it, and the film lasts
 * exactly the sum of all durations. A transition does not shorten anything:
 * the outgoing scene simply stays up a little longer underneath the incoming one.
 */
export function buildTimeline(film: FilmManifest): Timeline {
  const fps = film.fps ?? 30;
  const transitionType = film.transition?.type ?? 'fade';
  let cursor = 0;
  const scenes: TimelineScene[] = (film.scenes ?? []).map((scene, index) => {
    const frames = Math.max(1, Math.round((Number(scene.duration) || 1) * fps));
    const entry: TimelineScene = {
      index,
      number: index + 1,
      type: scene.type,
      section: scene.section ?? '',
      caption: sceneCaption(scene),
      startFrame: cursor,
      frames,
      startSeconds: cursor / fps,
      seconds: frames / fps,
    };
    cursor += frames;
    return entry;
  });
  const shortest = scenes.reduce((m, s) => Math.min(m, s.frames), Infinity);
  const wanted = transitionType === 'none' ? 0 : Math.round((film.transition?.seconds ?? 0.4) * fps);
  const transitionFrames = Math.max(0, Math.min(wanted, Math.floor(shortest / 2)));
  return {
    fps,
    transitionFrames,
    transitionType,
    scenes,
    totalFrames: Math.max(1, cursor),
    totalSeconds: cursor / fps,
  };
}

export function formatTime(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds - m * 60;
  return `${m}:${s.toFixed(1).padStart(4, '0')}`;
}
