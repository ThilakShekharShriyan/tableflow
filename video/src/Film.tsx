import React from 'react';
import {AbsoluteFill, interpolate, Sequence, useCurrentFrame} from 'remotion';
import {SceneView} from './scenes/SceneView';
import {AccentContext, colors, DEFAULT_ACCENT, font, M, SAFE_LEFT} from './theme';
import {buildTimeline} from './timeline';
import type {FilmManifest, MediaMap} from './types';

export type FilmProps = {
  film: FilmManifest;
  media: MediaMap;
};

const Incoming: React.FC<{
  index: number;
  frames: number;
  type: 'fade' | 'slide' | 'none';
  children: React.ReactNode;
}> = ({index, frames, type, children}) => {
  const frame = useCurrentFrame();
  if (index === 0 || type === 'none' || frames <= 0) return <>{children}</>;
  const opacity = interpolate(frame, [0, frames], [0, 1], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });
  const x =
    type === 'slide'
      ? interpolate(frame, [0, frames], [48, 0], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'})
      : 0;
  return (
    <AbsoluteFill style={{opacity, transform: x ? `translateX(${x}px)` : undefined}}>{children}</AbsoluteFill>
  );
};

const Subtitles: React.FC<{film: FilmManifest}> = ({film}) => {
  const frame = useCurrentFrame();
  const timeline = buildTimeline(film);
  const t = frame / timeline.fps;
  let text = '';
  let cueFrame = 0;
  for (const slot of timeline.scenes) {
    for (const cue of film.scenes[slot.index].say ?? []) {
      const start = slot.startSeconds + cue.at;
      if (t + 1e-6 >= start) {
        text = cue.text;
        cueFrame = Math.round(start * timeline.fps);
      }
    }
  }
  if (!text) return null;
  const opacity = interpolate(frame - cueFrame, [0, 5], [0, 1], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });
  return (
    <div
      style={{
        position: 'absolute',
        left: M,
        bottom: 36,
        width: SAFE_LEFT - M - 16,
        opacity,
        background: colors.ink,
        color: '#F7F7F5',
        borderRadius: 18,
        padding: '20px 28px',
        fontFamily: font,
        fontSize: 38,
        fontWeight: 600,
        lineHeight: 1.28,
      }}
    >
      {text}
    </div>
  );
};

export const Film: React.FC<FilmProps> = ({film, media}) => {
  const timeline = buildTimeline(film);
  return (
    <AbsoluteFill style={{background: colors.bg, fontFamily: font, color: colors.ink}}>
      <AccentContext.Provider value={film.accent ?? DEFAULT_ACCENT}>
        {timeline.scenes.map((slot, i) => {
          const hang = i < timeline.scenes.length - 1 ? timeline.transitionFrames : 0;
          return (
            <Sequence key={slot.index} from={slot.startFrame} durationInFrames={slot.frames + hang}>
              <Incoming index={i} frames={timeline.transitionFrames} type={timeline.transitionType}>
                <SceneView scene={film.scenes[slot.index]} media={media} defaults={film.defaults} />
              </Incoming>
            </Sequence>
          );
        })}
        <Subtitles film={film} />
      </AccentContext.Provider>
    </AbsoluteFill>
  );
};
