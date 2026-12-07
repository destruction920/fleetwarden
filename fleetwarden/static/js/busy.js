// "Working on it" lines that change every couple of seconds, so a wait never looks frozen.
// The line is picked by the clock, so it keeps moving even when the page redraws while it waits.
import { h, isLive } from './ui.js';

const MESSAGES = {
  parameters: ['Asking the server for its settings...', 'Cooking up 300+ parameters...', 'Checking which ones need a restart...',
    'Comparing values with their defaults...', 'Sorting them into categories...', 'Plating the table...'],
  databases: ['Knocking on the database server...', 'Counting your databases...', 'Measuring how big each one is...',
    'Checking owners and encodings...', 'Lining them up...'],
  'network settings': ['Checking who is allowed in...', 'Reading the access rules...', 'Looking at listen addresses and ports...',
    'Checking SSL...', 'Drawing the map...'],
  logs: ['Fetching the latest log lines...', 'Reading the logging settings...', 'Sorting errors from the chatter...',
    'Grouping entries by category...', 'Reading between the lines...'],
  metrics: ['Gathering the numbers...', 'Plotting CPU and memory...', 'Connecting the dots...', 'Polishing the charts...'],
  connect: ['Preparing connection details...', 'Writing ready-to-copy commands...'],
  generic: ['Talking to the server...', 'Warming up...', 'Preparing things...', 'Almost there...'],
};

export function busyText(what) {
  const list = MESSAGES[what] || MESSAGES.generic;
  return list[Math.floor(Date.now() / 2200) % list.length];
}

// A spinner with a changing line; it stops by itself once it leaves the page.
export function busyLine(what, { cls = 'busy' } = {}) {
  const text = h('span', { text: busyText(what) });
  const el = h('div', { class: cls }, h('span', { class: 'spin' }), text);
  const timer = setInterval(() => {
    if (!isLive(el) && el.dataset.started) { clearInterval(timer); return; }
    if (el.isConnected) el.dataset.started = '1';
    text.textContent = busyText(what);
  }, 700);
  return el;
}
