import React from 'react';
import {Gif} from '@remotion/gif';
import {Img, OffthreadVideo, interpolate, staticFile, useCurrentFrame, useVideoConfig} from 'remotion';
import {H, M, SAFE_TOP, TOP, colors, font, mono, tint, useAccent} from '../theme';
import type {
  Capture,
  Crop,
  DiagramScene,
  FilmManifest,
  FloorScene,
  FloorTable,
  MediaInfo,
  MediaMap,
  Scene,
  TableStatus,
} from '../types';

const STATUS_LABEL: Record<TableStatus, string> = {
  free: 'Free',
  held: 'Held',
  seated: 'Seated',
  ordered: 'Ordered',
  served: 'Eating',
  check: 'Check',
  cleaning: 'Clearing',
  attention: 'Overdue',
};

function clockSeconds(value: number | string | undefined): number {
  if (typeof value === 'number') return value;
  if (typeof value !== 'string') return 0;
  const match = /^(\d+):(\d{2})$/.exec(value.trim());
  if (!match) return Number(value) || 0;
  return Number(match[1]) * 60 + Number(match[2]);
}

function formatClock(seconds: number): string {
  const whole = Math.max(0, Math.floor(seconds));
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`;
}

function resolveCrop(scene: Partial<Crop> | undefined, defaults: Partial<Crop> | undefined): Crop {
  return {
    left: scene?.left ?? defaults?.left ?? 0,
    top: scene?.top ?? defaults?.top ?? 0,
    right: scene?.right ?? defaults?.right ?? 0,
    bottom: scene?.bottom ?? defaults?.bottom ?? 0,
  };
}

const Shell: React.FC<{section?: string; children: React.ReactNode}> = ({section, children}) => {
  const accent = useAccent();
  return (
    <div
      style={{
        position: 'absolute',
        inset: 0,
        background: colors.bg,
        fontFamily: font,
        color: colors.ink,
      }}
    >
      {section ? (
        <div
          style={{
            position: 'absolute',
            top: 40,
            left: M,
            color: accent,
            fontSize: 20,
            fontWeight: 650,
            letterSpacing: 1.6,
            textTransform: 'uppercase',
          }}
        >
          {section}
        </div>
      ) : null}
      <div style={{position: 'absolute', top: TOP, left: M, right: M, bottom: H - SAFE_TOP + 24}}>{children}</div>
    </div>
  );
};

const Caption: React.FC<{children: React.ReactNode}> = ({children}) => (
  <div style={{fontSize: 34, fontWeight: 620, lineHeight: 1.25, marginBottom: 22, maxWidth: 1500}}>{children}</div>
);

const Title: React.FC<{product: string; tagline: string; event?: string}> = ({product, tagline, event}) => {
  const accent = useAccent();
  return (
    <div style={{position: 'absolute', inset: 0, background: colors.bg, fontFamily: font, color: colors.ink}}>
      <div style={{position: 'absolute', left: 0, top: 0, bottom: 0, width: 14, background: accent}} />
      <div style={{position: 'absolute', left: 120, right: 480, top: 250}}>
        {event ? (
          <div style={{color: accent, fontSize: 22, fontWeight: 650, letterSpacing: 1.6, textTransform: 'uppercase'}}>
            {event}
          </div>
        ) : null}
        <div style={{fontSize: 132, fontWeight: 680, letterSpacing: -3, marginTop: 18, lineHeight: 0.95}}>{product}</div>
        <div style={{fontSize: 36, lineHeight: 1.35, color: colors.muted, marginTop: 28, maxWidth: 980}}>{tagline}</div>
      </div>
    </div>
  );
};

const Statement: React.FC<{lines: string[]; source?: string}> = ({lines, source}) => (
  <div style={{display: 'flex', flexDirection: 'column', justifyContent: 'center', height: '100%'}}>
    {lines.map((line) => (
      <div key={line} style={{fontSize: lines.length > 1 ? 42 : 52, fontWeight: 620, lineHeight: 1.3, marginBottom: 22, maxWidth: 1500}}>
        {line}
      </div>
    ))}
    {source ? <div style={{marginTop: 12, color: colors.muted, fontSize: 22}}>{source}</div> : null}
  </div>
);

function statusColor(status: TableStatus, accent: string): {fg: string; bg: string} {
  if (status === 'attention' || status === 'cleaning') return {fg: colors.alert, bg: colors.alertSoft};
  if (status === 'check' || status === 'held') return {fg: colors.warn, bg: colors.warnSoft};
  if (status === 'free') return {fg: colors.muted, bg: colors.soft};
  return {fg: accent, bg: tint(accent, 14)};
}

const TableCard: React.FC<{table: FloorTable; clock: number; hot: boolean}> = ({table, clock, hot}) => {
  const accent = useAccent();
  const tone = statusColor(hot ? 'attention' : table.status, accent);
  const label = hot ? table.label || 'Overdue' : table.label || STATUS_LABEL[table.status];
  return (
    <div
      style={{
        background: colors.surface,
        border: `1.5px solid ${hot ? colors.alert : colors.line}`,
        borderRadius: 16,
        padding: '14px 16px',
        minHeight: 118,
        boxSizing: 'border-box',
      }}
    >
      <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'baseline'}}>
        <div style={{fontSize: 28, fontWeight: 680}}>{table.id}</div>
        <div style={{fontFamily: mono, fontSize: 22, color: hot ? colors.alert : colors.ink}}>
          {table.status === 'free' ? '' : formatClock(clock)}
        </div>
      </div>
      <div style={{marginTop: 8, color: colors.muted, fontSize: 18}}>
        {table.party ? table.party : `${table.seats} seats`}
        {table.party ? ` · ${table.seats}` : ''}
      </div>
      <div
        style={{
          display: 'inline-block',
          marginTop: 10,
          background: tone.bg,
          color: tone.fg,
          borderRadius: 999,
          padding: '4px 10px',
          fontSize: 16,
          fontWeight: 650,
        }}
      >
        {label}
      </div>
    </div>
  );
};

const Floor: React.FC<{scene: FloorScene}> = ({scene}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const elapsed = frame / fps;
  const alertOn = !!scene.alert && elapsed >= scene.alert.at;
  const speed = scene.clockSpeed ?? 1;
  return (
    <div style={{height: '100%', display: 'flex', flexDirection: 'column'}}>
      {scene.caption ? <Caption>{scene.caption}</Caption> : null}
      <div style={{display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: 14}}>
        {scene.tables.map((table) => {
          const hot = alertOn && scene.alert?.table === table.id;
          const base = clockSeconds(table.clock);
          const clock = table.status === 'free' ? 0 : base + elapsed * speed;
          const shown: FloorTable = hot
            ? {...table, status: scene.alert?.status ?? 'attention', label: scene.alert?.label ?? table.label}
            : table;
          return <TableCard key={table.id} table={shown} clock={clock} hot={hot} />;
        })}
      </div>
      <div style={{marginTop: 16, display: 'flex', justifyContent: 'flex-end', minHeight: 108}}>
      {alertOn && scene.alert ? (
        <div
          style={{
            width: 520,
            background: colors.surface,
            border: `1px solid ${colors.line}`,
            borderRadius: 18,
            padding: '16px 18px',
            boxShadow: '0 10px 30px rgba(21, 24, 30, 0.08)',
          }}
        >
          <div style={{fontSize: 14, letterSpacing: 1.2, textTransform: 'uppercase', color: colors.alert, fontWeight: 700}}>
            {scene.alert.app ?? 'Staff phone'}
          </div>
          <div style={{fontSize: 22, fontWeight: 680, marginTop: 6}}>{scene.alert.title}</div>
          <div style={{fontSize: 20, color: colors.muted, marginTop: 4}}>{scene.alert.message}</div>
        </div>
      ) : null}
      </div>
    </div>
  );
};

const Frame: React.FC<{label?: string; children: React.ReactNode}> = ({label, children}) => (
  <div
    style={{
      background: colors.surface,
      border: `1px solid ${colors.line}`,
      borderRadius: 18,
      overflow: 'hidden',
      height: '100%',
      display: 'flex',
      flexDirection: 'column',
    }}
  >
    <div
      style={{
        height: 42,
        display: 'flex',
        alignItems: 'center',
        gap: 8,
        padding: '0 14px',
        borderBottom: `1px solid ${colors.line}`,
        background: colors.soft,
      }}
    >
      <span style={{width: 10, height: 10, borderRadius: 99, background: '#E2B5AE'}} />
      <span style={{width: 10, height: 10, borderRadius: 99, background: '#E4D3A4'}} />
      <span style={{width: 10, height: 10, borderRadius: 99, background: '#B7D0C4'}} />
      <span
        style={{
          marginLeft: 10,
          background: colors.surface,
          borderRadius: 999,
          padding: '4px 12px',
          fontSize: 14,
          color: colors.muted,
          fontFamily: mono,
        }}
      >
        {label || 'ASI:One'}
      </span>
    </div>
    <div style={{flex: 1, position: 'relative', minHeight: 0}}>{children}</div>
  </div>
);

const Missing: React.FC<{file: string}> = ({file}) => (
  <div
    style={{
      position: 'absolute',
      inset: 0,
      display: 'flex',
      flexDirection: 'column',
      justifyContent: 'center',
      padding: 28,
      background: colors.soft,
    }}
  >
    <div style={{fontFamily: mono, fontSize: 26}}>{file}</div>
    <div style={{marginTop: 10, color: colors.muted, fontSize: 20}}>Place this file in video/public/captures.</div>
  </div>
);

const CaptureView: React.FC<{
  capture: Capture;
  info: MediaInfo | undefined;
  frameLabel?: string;
  badge?: string;
  defaultCrop?: Partial<Crop>;
}> = ({capture, info, frameLabel, badge, defaultCrop}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const crop = resolveCrop(capture.crop, defaultCrop);
  const visW = Math.max(0.05, 1 - crop.left - crop.right);
  const visH = Math.max(0.05, 1 - crop.top - crop.bottom);
  const focus = capture.focus;
  const start = Math.round((focus?.at ?? 1.2) * fps);
  const dur = Math.max(1, Math.round((focus?.duration ?? 1.6) * fps));
  const zoom = focus
    ? interpolate(frame, [start, start + dur], [1, 1.28], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'})
    : 1;
  const origin = focus
    ? `${(focus.x + focus.w / 2) * 100}% ${(focus.y + focus.h / 2) * 100}%`
    : '50% 50%';
  const mark = capture.highlight;
  const markAt = Math.round((mark?.at ?? (focus ? (focus.at ?? 1.2) + (focus.duration ?? 1.6) : 1)) * fps);
  const showMark = !!mark && frame >= markAt;
  const src = staticFile(`captures/${capture.file}`);
  const box: React.CSSProperties = {
    position: 'absolute',
    width: `${100 / visW}%`,
    height: `${100 / visH}%`,
    left: `${(-crop.left / visW) * 100}%`,
    top: `${(-crop.top / visH) * 100}%`,
  };
  const mediaStyle: React.CSSProperties = {objectFit: 'fill'};
  let media: React.ReactNode = <Missing file={capture.file} />;
  if (info?.exists && info.kind === 'video') {
    media = (
      <OffthreadVideo
        src={src}
        playbackRate={capture.speed ?? 1}
        trimBefore={Math.round((capture.startAt ?? 0) * fps)}
        style={{...box, ...mediaStyle}}
      />
    );
  } else if (info?.exists && info.kind === 'gif') {
    media = <Gif src={src} fit="fill" playbackRate={capture.speed ?? 1} style={box} />;
  } else if (info?.exists) {
    media = <Img src={src} style={{...box, ...mediaStyle}} />;
  }
  return (
    <Frame label={badge || frameLabel}>
      <div style={{position: 'absolute', inset: 0, overflow: 'hidden', transform: `scale(${zoom})`, transformOrigin: origin}}>
        {media}
        {showMark && mark ? (
          <div
            style={{
              position: 'absolute',
              left: `${mark.x * 100}%`,
              top: `${mark.y * 100}%`,
              width: `${mark.w * 100}%`,
              height: `${mark.h * 100}%`,
              border: `3px solid ${colors.alert}`,
              borderRadius: 12,
              boxShadow: mark.style === 'pulse' ? `0 0 0 8px ${colors.alertSoft}` : undefined,
            }}
          />
        ) : null}
      </div>
    </Frame>
  );
};

const Split: React.FC<{
  scene: Extract<Scene, {type: 'split'}>;
  media: MediaMap;
  frameLabel?: string;
  defaultCrop?: Partial<Crop>;
}> = ({scene, media, frameLabel, defaultCrop}) => {
  const frame = useCurrentFrame();
  const {fps, durationInFrames} = useVideoConfig();
  const accent = useAccent();
  const showFlow = frame / fps >= (scene.flowAt ?? (durationInFrames / fps) * 0.35);
  const flow = scene.flow ?? 'left-to-right';
  return (
    <div style={{height: '100%', display: 'flex', flexDirection: 'column'}}>
      {scene.caption ? <Caption>{scene.caption}</Caption> : null}
      <div style={{flex: 1, display: 'grid', gridTemplateColumns: '1fr 72px 1fr', minHeight: 0, gap: 8}}>
        <CaptureView capture={scene.left} info={media[scene.left.file]} frameLabel={frameLabel} badge={scene.left.label} defaultCrop={defaultCrop} />
        <div style={{display: 'flex', alignItems: 'center', justifyContent: 'center', color: accent, fontSize: 34}}>
          {showFlow && flow !== 'none' ? (
            <div style={{textAlign: 'center'}}>
              <div>{flow === 'right-to-left' ? '←' : '→'}</div>
              {scene.flowLabel ? <div style={{fontSize: 14, marginTop: 6}}>{scene.flowLabel}</div> : null}
            </div>
          ) : null}
        </div>
        <CaptureView capture={scene.right} info={media[scene.right.file]} frameLabel={frameLabel} badge={scene.right.label} defaultCrop={defaultCrop} />
      </div>
    </div>
  );
};

const Diagram: React.FC<{scene: DiagramScene}> = ({scene}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const accent = useAccent();
  const count = Math.max(1, scene.steps.length);
  const step = Math.min(count - 1, Math.floor((frame / fps / scene.duration) * count));
  const visible = (n: number | undefined) => (n ?? 0) <= step;
  const byId = Object.fromEntries(scene.boxes.map((box) => [box.id, box]));
  return (
    <div style={{height: '100%', display: 'flex', flexDirection: 'column'}}>
      {scene.title ? <Caption>{scene.title}</Caption> : null}
      <div style={{flex: 1, position: 'relative', minHeight: 0}}>
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" style={{position: 'absolute', inset: 0, width: '100%', height: '100%'}}>
          {scene.arrows.filter((arrow) => visible(arrow.step) && byId[arrow.from] && byId[arrow.to]).map((arrow) => (
            <line
              key={`${arrow.from}-${arrow.to}-${arrow.label ?? ''}`}
              x1={byId[arrow.from].x}
              y1={byId[arrow.from].y}
              x2={byId[arrow.to].x}
              y2={byId[arrow.to].y}
              stroke={accent}
              strokeWidth={0.35}
              strokeDasharray={arrow.dashed ? '1.4 1' : undefined}
            />
          ))}
        </svg>
        {scene.arrows.filter((arrow) => visible(arrow.step) && arrow.label && byId[arrow.from] && byId[arrow.to]).map((arrow) => (
          <div
            key={`${arrow.from}-${arrow.to}-label`}
            style={{
              position: 'absolute',
              left: `${(byId[arrow.from].x + byId[arrow.to].x) / 2}%`,
              top: `${(byId[arrow.from].y + byId[arrow.to].y) / 2}%`,
              transform: 'translate(-50%, -50%)',
              background: colors.bg,
              color: accent,
              fontSize: 16,
              fontWeight: 650,
              padding: '2px 8px',
              borderRadius: 999,
            }}
          >
            {arrow.label}
          </div>
        ))}
        {scene.boxes.filter((box) => visible(box.step)).map((box) => {
          const w = box.w ?? 22;
          const h = box.h ?? 15;
          return (
            <div
              key={box.id}
              style={{
                position: 'absolute',
                left: `${box.x - w / 2}%`,
                top: `${box.y - h / 2}%`,
                width: `${w}%`,
                height: `${h}%`,
                background: box.accent ? accent : colors.surface,
                color: box.accent ? '#fff' : colors.ink,
                border: `1.5px solid ${box.accent ? accent : colors.line}`,
                borderRadius: 14,
                display: 'flex',
                flexDirection: 'column',
                justifyContent: 'center',
                padding: '0 12px',
                boxSizing: 'border-box',
              }}
            >
              <div style={{fontSize: 20, fontWeight: 700, lineHeight: 1.15}}>{box.label}</div>
              {box.sub ? <div style={{fontSize: 14, opacity: 0.8, marginTop: 4}}>{box.sub}</div> : null}
            </div>
          );
        })}
      </div>
      <div style={{fontSize: 26, lineHeight: 1.3, minHeight: 72}}>{scene.steps[step]}</div>
    </div>
  );
};

const Compare: React.FC<{scene: Extract<Scene, {type: 'compare'}>}> = ({scene}) => {
  const accent = useAccent();
  const highlight = scene.highlightColumn ?? scene.columns.length - 1;
  return (
    <div style={{height: '100%', display: 'flex', flexDirection: 'column'}}>
      {scene.title ? <Caption>{scene.title}</Caption> : null}
      <div style={{display: 'grid', gridTemplateColumns: `1.1fr repeat(${scene.columns.length - 1}, 1fr)`, gap: 8}}>
        {scene.columns.map((heading, i) => (
          <div key={`h-${i}`} style={{fontSize: 18, fontWeight: 700, color: i === highlight ? accent : colors.muted, padding: '0 12px 8px'}}>
            {heading}
          </div>
        ))}
        {scene.rows.map((row, r) =>
          row.map((cell, c) => (
            <div
              key={`${r}-${c}`}
              style={{
                background: c === highlight ? tint(accent, 12) : colors.surface,
                borderRadius: 12,
                padding: '14px 12px',
                fontSize: 20,
                fontWeight: c === 0 ? 680 : 500,
                lineHeight: 1.25,
              }}
            >
              {cell}
            </div>
          )),
        )}
      </div>
      {scene.footnote ? <div style={{marginTop: 16, color: colors.muted, fontSize: 18}}>{scene.footnote}</div> : null}
    </div>
  );
};

const Stats: React.FC<{scene: Extract<Scene, {type: 'stats'}>}> = ({scene}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const accent = useAccent();
  const p = interpolate(frame, [0.3 * fps, 1.4 * fps], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  return (
    <div style={{height: '100%', display: 'flex', flexDirection: 'column'}}>
      {scene.title ? <Caption>{scene.title}</Caption> : null}
      <div style={{display: 'grid', gridTemplateColumns: `repeat(${scene.items.length}, 1fr)`, gap: 18, flex: 1}}>
        {scene.items.map((item) => {
          const shown = item.value * p;
          const text = shown.toFixed(item.decimals ?? 0);
          return (
            <div key={item.label} style={{background: colors.surface, borderRadius: 18, padding: 24, border: `1px solid ${colors.line}`}}>
              <div style={{fontSize: 72, fontWeight: 700, color: accent, letterSpacing: -2, fontVariantNumeric: 'tabular-nums'}}>
                {item.prefix ?? ''}
                {text}
                {item.suffix ?? ''}
              </div>
              <div style={{fontSize: 24, marginTop: 12, lineHeight: 1.3}}>{item.label}</div>
            </div>
          );
        })}
      </div>
      {scene.footnote ? <div style={{marginTop: 18, color: colors.muted, fontSize: 20}}>{scene.footnote}</div> : null}
    </div>
  );
};

const Checklist: React.FC<{scene: Extract<Scene, {type: 'checklist'}>}> = ({scene}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const accent = useAccent();
  const step = scene.duration / Math.max(1, scene.items.length);
  return (
    <div style={{height: '100%', display: 'flex', flexDirection: 'column'}}>
      {scene.title ? <Caption>{scene.title}</Caption> : null}
      <div style={{display: 'flex', flexDirection: 'column', gap: 10}}>
        {scene.items.map((item, i) => {
          const on = frame / fps >= Math.max(0.15, i * step);
          return (
            <div key={item.text} style={{display: 'flex', gap: 16, opacity: on ? 1 : 0, alignItems: 'flex-start'}}>
              <div
                style={{
                  width: 34,
                  height: 34,
                  borderRadius: 99,
                  background: on ? accent : colors.soft,
                  color: on ? '#fff' : colors.muted,
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  fontWeight: 700,
                  flex: 'none',
                }}
              >
                {i + 1}
              </div>
              <div>
                <div style={{fontSize: 26, fontWeight: 680}}>{item.text}</div>
                {item.detail ? <div style={{fontSize: 20, color: colors.muted, marginTop: 2}}>{item.detail}</div> : null}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
};

const End: React.FC<{product: string; handles?: string[]; repo?: string; thanks?: string}> = ({
  product,
  handles,
  repo,
  thanks,
}) => {
  const accent = useAccent();
  return (
    <div style={{position: 'absolute', inset: 0, background: accent, color: '#fff', fontFamily: font}}>
      <div style={{position: 'absolute', left: 120, right: 480, top: 280}}>
        <div style={{fontSize: 96, fontWeight: 700, letterSpacing: -2}}>{product}</div>
        {handles?.length ? (
          <div style={{fontSize: 28, marginTop: 22, opacity: 0.92}}>{handles.join('   ·   ')}</div>
        ) : null}
        {repo ? <div style={{fontFamily: mono, fontSize: 22, marginTop: 14, opacity: 0.85}}>{repo}</div> : null}
        {thanks ? <div style={{fontSize: 26, marginTop: 28, maxWidth: 900, lineHeight: 1.35}}>{thanks}</div> : null}
      </div>
    </div>
  );
};

const CaptureScene: React.FC<{
  scene: Extract<Scene, {type: 'capture'}>;
  media: MediaMap;
  frameLabel?: string;
  defaultCrop?: Partial<Crop>;
}> = ({scene, media, frameLabel, defaultCrop}) => (
  <div style={{height: '100%', display: 'flex', flexDirection: 'column'}}>
    {scene.caption ? <Caption>{scene.caption}</Caption> : null}
    <div style={{flex: 1, minHeight: 0}}>
      <CaptureView capture={scene} info={media[scene.file]} frameLabel={frameLabel} badge={scene.label} defaultCrop={defaultCrop} />
    </div>
    {scene.note ? <div style={{marginTop: 10, color: colors.muted, fontSize: 20}}>{scene.note}</div> : null}
  </div>
);

export const SceneView: React.FC<{
  scene: Scene;
  media: MediaMap;
  defaults?: FilmManifest['defaults'];
}> = ({scene, media, defaults}) => {
  const body = (() => {
    switch (scene.type) {
      case 'title':
        return <Title product={scene.product} tagline={scene.tagline} event={scene.event} />;
      case 'statement':
        return <Statement lines={scene.lines} source={scene.source} />;
      case 'capture':
        return <CaptureScene scene={scene} media={media} frameLabel={defaults?.frameLabel} defaultCrop={defaults?.crop} />;
      case 'split':
        return <Split scene={scene} media={media} frameLabel={defaults?.frameLabel} defaultCrop={defaults?.crop} />;
      case 'floor':
        return <Floor scene={scene} />;
      case 'diagram':
        return <Diagram scene={scene} />;
      case 'compare':
        return <Compare scene={scene} />;
      case 'stats':
        return <Stats scene={scene} />;
      case 'checklist':
        return <Checklist scene={scene} />;
      case 'end':
        return <End product={scene.product} handles={scene.handles} repo={scene.repo} thanks={scene.thanks} />;
    }
  })();
  if (scene.type === 'title' || scene.type === 'end') return body;
  return <Shell section={scene.section}>{body}</Shell>;
};
