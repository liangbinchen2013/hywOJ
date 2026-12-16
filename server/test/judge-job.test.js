import test from 'node:test';
import assert from 'node:assert/strict';
import { normalizeJob } from '../src/core/judge.js';

// Regression: the original submit() enqueued `lang` at the top level and put
// uid/username inside a nested `job`, while runJob() read `language` at the top
// level. C++ jobs therefore fell through to python3 main.txt and failed with a
// SyntaxError, but rejudge() (which used `language`) worked. normalizeJob is
// the single canonical shape every producer now funnels through.

test('normalizeJob reads canonical language field from submit shape', () => {
  const job = normalizeJob({ sid: 1, code: 'int main(){}', language: 'cpp14', pid: 2, uid: 3, username: 'u' });
  assert.equal(job.language, 'cpp14');
  assert.equal(job.code, 'int main(){}');
  assert.equal(job.sid, 1);
  assert.equal(job.pid, 2);
  assert.equal(job.uid, 3);
  assert.equal(job.username, 'u');
  assert.equal(job.rejudge, false);
});

test('normalizeJob recovers language/uid/username from legacy nested shape', () => {
  const job = normalizeJob({ sid: 5, code: 'x', lang: 'cpp14', pid: 6, job: { sid: 5, uid: 7, username: 'legacy', lang: 'cpp14' } });
  assert.equal(job.language, 'cpp14');
  assert.equal(job.uid, 7);
  assert.equal(job.username, 'legacy');
});

test('normalizeJob prefers top-level language over legacy lang', () => {
  const job = normalizeJob({ language: 'python3', lang: 'cpp14' });
  assert.equal(job.language, 'python3');
});

test('normalizeJob defaults are safe for a non-language payload', () => {
  const job = normalizeJob({});
  assert.equal(job.language, '');
  assert.equal(job.code, '');
  assert.equal(job.scoring, 'average');
  assert.equal(job.sid, 0);
});

test('normalizeJob preserves cases and rejudge flag', () => {
  const cases = [['in', 'out', 1000, 1024, 10]];
  const job = normalizeJob({ sid: 9, language: 'plusc', cases, rejudge: true });
  assert.equal(job.rejudge, true);
  assert.deepEqual(job.cases, cases);
});
