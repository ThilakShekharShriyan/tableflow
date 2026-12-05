// Shape of src/film.json. Every field a scene accepts is listed here.

/** A rectangle in fractions (0..1) of the cropped capture. */
export type Rect = {x: number; y: number; w: number; h: number};

/** Fractions (0..1) of the raw capture to cut away on each side. */
export type Crop = {left: number; top: number; right: number; bottom: number};

export type Focus = Rect & {
  /** Seconds into the scene when the zoom starts. Default 1.2. */
  at?: number;
  /** Seconds the zoom takes. Default 1.6. */
  duration?: number;
};

export type Highlight = Rect & {
  /** "box" is a steady outline, "pulse" adds an expanding ring. Default "box". */
  style?: 'box' | 'pulse';
  /** Seconds into the scene when it appears. Default: after the zoom, or 1.0. */
  at?: number;
};

export type Capture = {
  /** File name inside public/captures/. */
  file: string;
  /** Overrides the default crop; give only the sides you want to change. */
  crop?: Partial<Crop>;
  focus?: Focus;
  highlight?: Highlight;
  /** Clips only: playback speed factor. Default 1 (real time). */
  speed?: number;
  /** Clips only: seconds of the source to skip at the start. Default 0. */
  startAt?: number;
};

/** One sentence of the read-aloud script. `at` is seconds from the start of the scene. */
export type SayCue = {at: number; text: string};

type Base = {
  /** Seconds on screen. */
  duration: number;
  /** Small label at the top left ("Guest", "Staff", ...). Omit to hide it. */
  section?: string;
  /** Spoken subtitles, in order. Each line stays up until the next one. */
  say?: SayCue[];
};

export type TitleScene = Base & {
  type: 'title';
  product: string;
  tagline: string;
  event?: string;
};

export type StatementScene = Base & {
  type: 'statement';
  /** One or two sentences. */
  lines: string[];
  source?: string;
};

export type CaptureScene = Base &
  Capture & {
    type: 'capture';
    caption?: string;
    /** Step label, e.g. "Guest" or "Staff". */
    label?: string;
    /** Small line under the caption, e.g. "Wait cut" or "Stripe test mode". */
    note?: string;
  };

export type SplitSide = Capture & {label?: string};

export type SplitScene = Base & {
  type: 'split';
  caption?: string;
  left: SplitSide;
  right: SplitSide;
  /** Direction of the arrow between the two chats. Default "left-to-right". */
  flow?: 'left-to-right' | 'right-to-left' | 'none';
  /** Seconds into the scene when the arrow appears. Default 35% of the scene. */
  flowAt?: number;
  flowLabel?: string;
};

export type TableStatus =
  | 'free'
  | 'held'
  | 'seated'
  | 'ordered'
  | 'served'
  | 'check'
  | 'cleaning'
  | 'attention';

export type FloorTable = {
  id: string;
  seats: number;
  status: TableStatus;
  /** Clock at the start of the scene: seconds, or "m:ss". Free tables show no clock. */
  clock?: number | string;
  party?: string;
  /** Replaces the default status label. */
  label?: string;
};

export type FloorScene = Base & {
  type: 'floor';
  caption?: string;
  /** Up to 12 tables, drawn 4 per row. */
  tables: FloorTable[];
  /** Clock seconds per film second. Default 1. */
  clockSpeed?: number;
  alert?: {
    table: string;
    /** Seconds into the scene when the table changes. */
    at: number;
    status?: TableStatus;
    label?: string;
    /** Notification text. */
    app?: string;
    title: string;
    message: string;
  };
};

export type DiagramBox = {
  id: string;
  label: string;
  sub?: string;
  /** Centre of the box, 0..100 across and down the drawing area. */
  x: number;
  y: number;
  /** Size in the same units. Default 22 x 15. */
  w?: number;
  h?: number;
  /** Step at which the box appears. Default 0. */
  step?: number;
  /** Draws the box in the accent colour. */
  accent?: boolean;
};

export type DiagramArrow = {
  from: string;
  to: string;
  label?: string;
  /** Step at which the arrow appears. Default 0. */
  step?: number;
  dashed?: boolean;
};

export type DiagramScene = Base & {
  type: 'diagram';
  title?: string;
  /** Up to 8 boxes. */
  boxes: DiagramBox[];
  arrows: DiagramArrow[];
  /** One caption per step; the number of steps is the length of this list. */
  steps: string[];
};

export type CompareScene = Base & {
  type: 'compare';
  title?: string;
  /** Up to 4 column headings; the first heads the row labels and may be "". */
  columns: string[];
  /** Up to 5 rows, one cell per column. */
  rows: string[][];
  /** Index into columns (0-based) of the column to highlight. */
  highlightColumn?: number;
  footnote?: string;
};

export type StatItem = {
  value: number;
  label: string;
  prefix?: string;
  suffix?: string;
  decimals?: number;
};

export type StatsScene = Base & {
  type: 'stats';
  title?: string;
  /** Up to 4. */
  items: StatItem[];
  footnote?: string;
};

export type ChecklistScene = Base & {
  type: 'checklist';
  title?: string;
  items: {text: string; detail?: string}[];
};

export type EndScene = Base & {
  type: 'end';
  product: string;
  handles?: string[];
  repo?: string;
  thanks?: string;
};

export type Scene =
  | TitleScene
  | StatementScene
  | CaptureScene
  | SplitScene
  | FloorScene
  | DiagramScene
  | CompareScene
  | StatsScene
  | ChecklistScene
  | EndScene;

export type FilmManifest = {
  fps?: number;
  /** Accent colour, any CSS colour. */
  accent?: string;
  transition?: {type?: 'fade' | 'slide' | 'none'; seconds?: number};
  defaults?: {
    /** Crop applied to every capture unless the scene overrides a side. */
    crop?: Partial<Crop>;
    /** Text in the address pill of the browser frame. */
    frameLabel?: string;
  };
  scenes: Scene[];
};

export type MediaInfo = {
  exists: boolean;
  kind: 'image' | 'video' | 'gif' | 'unknown';
  width?: number;
  height?: number;
};

export type MediaMap = Record<string, MediaInfo>;
