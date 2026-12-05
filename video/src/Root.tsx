import React from 'react';
import {Composition, getStaticFiles} from 'remotion';
import filmJson from './film.json';
import {Film, type FilmProps} from './Film';
import {buildTimeline, captureFiles, validateFilm, HEIGHT, WIDTH} from './timeline';
import type {FilmManifest, MediaInfo, MediaMap} from './types';

const film = filmJson as FilmManifest;

function kindOf(name: string): MediaInfo['kind'] {
  const n = name.toLowerCase();
  if (/\.(png|jpe?g|webp)$/.test(n)) return 'image';
  if (/\.(mp4|webm|mov)$/.test(n)) return 'video';
  if (n.endsWith('.gif')) return 'gif';
  return 'unknown';
}

function mediaMap(manifest: FilmManifest): MediaMap {
  const present = new Set(getStaticFiles().map((file) => file.name));
  const media: MediaMap = {};
  for (const file of captureFiles(manifest)) {
    media[file] = {exists: present.has(`captures/${file}`), kind: kindOf(file)};
  }
  return media;
}

export const Root: React.FC = () => {
  return (
    <Composition
      id="TableFlow"
      component={Film}
      durationInFrames={300}
      fps={30}
      width={WIDTH}
      height={HEIGHT}
      defaultProps={{film, media: {}} satisfies FilmProps}
      calculateMetadata={() => {
        const errors = validateFilm(film);
        if (errors.length) throw new Error(errors.join('\n'));
        const timeline = buildTimeline(film);
        return {
          durationInFrames: timeline.totalFrames,
          fps: timeline.fps,
          width: WIDTH,
          height: HEIGHT,
          props: {film, media: mediaMap(film)},
        };
      }}
    />
  );
};
