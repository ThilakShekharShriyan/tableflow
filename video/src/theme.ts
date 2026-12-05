import {createContext, useContext} from 'react';

export const W = 1920;
export const H = 1080;

/** Outer margin, and the band the scene content lives in (below the section label). */
export const M = 72;
export const TOP = 112;
export const BOTTOM = 1016;

/** The bottom-right corner reserved for the face-camera bubble. */
export const SAFE = {w: 420, h: 420};
/** Content that reaches below SAFE_TOP must stay left of SAFE_LEFT. */
export const SAFE_LEFT = W - SAFE.w - 40;
export const SAFE_TOP = H - SAFE.h - 20;

export const colors = {
  bg: '#F5F5F2',
  surface: '#FFFFFF',
  ink: '#15181E',
  muted: '#566070',
  line: '#D8DCE2',
  soft: '#E9EBEE',
  alert: '#B42318',
  alertSoft: '#FCEBE8',
  warn: '#8A5200',
  warnSoft: '#FAEFD8',
};

export const font =
  '-apple-system, BlinkMacSystemFont, "SF Pro Display", "Helvetica Neue", Helvetica, Arial, sans-serif';
export const mono = 'ui-monospace, "SF Mono", Menlo, Consolas, monospace';

export const DEFAULT_ACCENT = '#0F766E';

export const AccentContext = createContext<string>(DEFAULT_ACCENT);
export const useAccent = () => useContext(AccentContext);

/** A pale version of a colour, for fills behind text. */
export const tint = (color: string, percent = 12) =>
  `color-mix(in srgb, ${color} ${percent}%, white)`;
