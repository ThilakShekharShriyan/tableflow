import {readFileSync} from 'node:fs';
import {buildTimeline, formatTime, validateFilm} from '../src/timeline.ts';

const film = JSON.parse(readFileSync(new URL('../src/film.json', import.meta.url), 'utf8'));
const errors = validateFilm(film);
if (errors.length) {
  console.error(errors.join('\n'));
  process.exit(1);
}
const timeline = buildTimeline(film);
const total = formatTime(timeline.totalSeconds);
console.log(
  `${timeline.fps} fps · ${timeline.transitionType} ${timeline.transitionFrames}f · ${total} · ${timeline.totalFrames} frames`,
);
console.log('\nRead this aloud with the picture:\n');
for (const scene of timeline.scenes) {
  const caption = scene.caption.replace(/\s+/g, ' ').slice(0, 88);
  console.log(
    `${String(scene.number).padStart(2, '0')}  ${formatTime(scene.startSeconds).padStart(7, ' ')}  ${scene.seconds.toFixed(1).padStart(5, ' ')}s  ${scene.type.padEnd(10, ' ')}  ${caption}`,
  );
  for (const cue of film.scenes[scene.index].say ?? []) {
    console.log(`      ${formatTime(scene.startSeconds + cue.at).padStart(7, ' ')}  ${cue.text}`);
  }
}
if (timeline.totalSeconds < 60 || timeline.totalSeconds > 300) {
  console.error(`Film is ${total}. The submission window is 3:00 to 5:00 for the live recording; this cut is a motion piece.`);
}
