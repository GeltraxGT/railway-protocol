'use strict';
/*
 * Railway Protocol — in-browser simulation.
 *
 * This mirrors the rules in CONTRACT.md (block sections, a single-track
 * stretch, fifo / priority / railway policies on identical demand). It is
 * a simulation only: not live railway data and not the Python core.
 *
 * Model notes:
 * - Stations 0..6, blocks 0..5 between adjacent stations.
 * - Blocks 2 and 3 (Cinder -> Dune Halt -> Ember) are single-track: one
 *   train either direction, and Dune Halt has no passing loop.
 * - A train holds the block behind it until it can enter the next block.
 *   That is what makes nose-to-nose deadlock possible: an eastbound train
 *   at Dune Halt holding block 2 wants block 3, while a westbound train
 *   at Dune Halt holding block 3 wants block 2. Neither can legally move.
 * - Double-track blocks carry one train per direction.
 * - `railway` adds route locking: reserve the whole single-track stretch
 *   end-to-end before entering, plus class priority with aging.
 */

var STATIONS = ['Alder', 'Birch', 'Cinder', 'Dune Halt', 'Ember', 'Flint', 'Gale'];
var SINGLE_TRACK_BLOCKS = [2, 3];
var STRETCH_ENTRY = { '1': 2, '-1': 3 }; // direction -> entry block

var CLASS_INFO = {
  express: { rank: 0, blockTime: 1.0, dwell: 0.0, label: 'EXPRESS' },
  local:   { rank: 1, blockTime: 1.4, dwell: 0.7, label: 'LOCAL' },
  freight: { rank: 2, blockTime: 2.2, dwell: 0.5, label: 'FREIGHT' }
};

/* Identical seeded demand for every policy. Switching policy resets the
 * clock and replays exactly this list — nothing is re-rolled. */
var DEMAND = [
  { id: 'E1', cls: 'express', dir: 1,  depart: 0.0 },
  { id: 'L1', cls: 'local',   dir: -1, depart: 1.5 },
  { id: 'F1', cls: 'freight', dir: -1, depart: 3.0 },
  { id: 'L2', cls: 'local',   dir: 1,  depart: 3.0 },
  { id: 'F2', cls: 'freight', dir: 1,  depart: 3.2 },
  { id: 'E2', cls: 'express', dir: 1,  depart: 3.8 },
  { id: 'E3', cls: 'express', dir: -1, depart: 6.5 },
  { id: 'L3', cls: 'local',   dir: -1, depart: 9.5 }
];

var POLICIES = ['fifo', 'priority', 'railway'];

function isSingleTrack(block) {
  return SINGLE_TRACK_BLOCKS.indexOf(block) !== -1;
}

function freeFlowArrival(spec) {
  var info = CLASS_INFO[spec.cls];
  // 6 blocks, dwell at the 5 intermediate stations.
  return spec.depart + 6 * info.blockTime + 5 * info.dwell;
}

function createSimulation(policy) {
  if (POLICIES.indexOf(policy) === -1) throw new Error('unknown policy: ' + policy);
  var trains = DEMAND.map(function (spec) {
    return {
      id: spec.id,
      cls: spec.cls,
      dir: spec.dir,
      depart: spec.depart,
      origin: spec.dir === 1 ? 0 : STATIONS.length - 1,
      dest: spec.dir === 1 ? STATIONS.length - 1 : 0,
      station: spec.dir === 1 ? 0 : STATIONS.length - 1,
      state: 'scheduled', // scheduled | waiting | moving | dwelling | completed
      heldBlock: null,    // block occupied / held behind the train
      from: null,
      to: null,
      progress: 0,
      duration: 0,
      dwellLeft: 0,
      waitSince: null,
      waitLogged: false,
      deadlocked: false,
      arrival: null,
      delay: null,
      freeFlow: freeFlowArrival(spec)
    };
  });
  return {
    policy: policy,
    time: 0,
    trains: trains,
    reservation: null, // train id holding the single-track route lock
    deadlocks: 0,
    deadlockMessage: '',
    finished: false,
    events: []
  };
}

function logEvent(sim, text) {
  sim.events.push({ time: sim.time, text: text });
  if (sim.events.length > 60) sim.events.shift();
}

function wantBlock(train) {
  return Math.min(train.station, train.station + train.dir);
}

function isStretchEntry(train, block) {
  return STRETCH_ENTRY[String(train.dir)] === block;
}

function isStretchSecond(train, block) {
  return isSingleTrack(block) && !isStretchEntry(train, block);
}

function holderOf(sim, block, dir) {
  // Train whose occupation conflicts with entering `block` travelling `dir`.
  for (var i = 0; i < sim.trains.length; i++) {
    var t = sim.trains[i];
    if (t.heldBlock !== block) continue;
    if (isSingleTrack(block) || t.dir === dir) return t;
  }
  return null;
}

function canEnter(sim, train, block) {
  if (holderOf(sim, block, train.dir)) return false;
  if (sim.policy === 'railway') {
    if (isStretchEntry(train, block)) {
      // Route locking: the whole stretch must be clear and unreserved
      // before a train may enter it. Lookahead: never enter unless the
      // exit is clear.
      if (sim.reservation && sim.reservation !== train.id) return false;
      for (var i = 0; i < SINGLE_TRACK_BLOCKS.length; i++) {
        if (holderOf(sim, SINGLE_TRACK_BLOCKS[i], train.dir)) return false;
      }
    } else if (isStretchSecond(train, block)) {
      if (sim.reservation !== train.id) return false;
    }
  }
  return true;
}

function winnerOrder(sim, a, b) {
  var waitA = sim.time - a.waitSince;
  var waitB = sim.time - b.waitSince;
  if (sim.policy === 'fifo') {
    if (a.waitSince !== b.waitSince) return a.waitSince - b.waitSince;
  } else if (sim.policy === 'priority') {
    var rankDiff = CLASS_INFO[a.cls].rank - CLASS_INFO[b.cls].rank;
    if (rankDiff !== 0) return rankDiff;
    if (a.waitSince !== b.waitSince) return a.waitSince - b.waitSince;
  } else { // railway: class priority with aging, so locals cannot starve
    var scoreA = CLASS_INFO[a.cls].rank - waitA / 8;
    var scoreB = CLASS_INFO[b.cls].rank - waitB / 8;
    if (Math.abs(scoreA - scoreB) > 1e-9) return scoreA - scoreB;
    if (a.waitSince !== b.waitSince) return a.waitSince - b.waitSince;
  }
  if (a.depart !== b.depart) return a.depart - b.depart;
  return a.id < b.id ? -1 : 1;
}

function grantMoves(sim) {
  var moved = true;
  while (moved) {
    moved = false;
    var byBlock = {};
    sim.trains.forEach(function (t) {
      if (t.state !== 'waiting' || t.deadlocked) return;
      var block = wantBlock(t);
      if (!byBlock[block]) byBlock[block] = [];
      byBlock[block].push(t);
    });
    Object.keys(byBlock).sort().forEach(function (key) {
      var block = Number(key);
      var eligible = byBlock[key].filter(function (t) {
        return t.state === 'waiting' && canEnter(sim, t, block);
      });
      if (!eligible.length) return;
      eligible.sort(function (a, b) { return winnerOrder(sim, a, b); });
      var train = eligible[0];

      if (sim.policy === 'railway' && isStretchEntry(train, block)) {
        sim.reservation = train.id;
        logEvent(sim, train.id + ' (' + train.cls + ') locked the whole ' +
          'single-track stretch route before entering.');
      }
      // Leaving the stretch releases the route lock once the train clears
      // into the double-track block beyond it.
      var leavingStretch =
        (train.dir === 1 && block === 4) || (train.dir === -1 && block === 1);
      if (leavingStretch && sim.reservation === train.id) {
        sim.reservation = null;
        logEvent(sim, train.id + ' cleared the single-track stretch; route lock released.');
      }
      if (isStretchEntry(train, block) && sim.policy !== 'railway') {
        logEvent(sim, train.id + ' (' + train.cls + ') entered the single-track ' +
          'stretch at ' + STATIONS[train.station] + ' with no route lock.');
      }

      train.heldBlock = block; // releases the block behind by overwriting
      train.from = train.station;
      train.to = train.station + train.dir;
      train.progress = 0;
      train.duration = CLASS_INFO[train.cls].blockTime;
      train.state = 'moving';
      train.waitSince = null;
      train.waitLogged = false;
      moved = true;
    });
  }
}

function detectDeadlock(sim) {
  // Wait-for graph among trains stopped at signals: train -> holder of the
  // block it wants. A cycle is a deadlock: no train in it can legally move.
  var waiting = sim.trains.filter(function (t) { return t.state === 'waiting'; });
  var edge = {};
  waiting.forEach(function (t) {
    var holder = holderOf(sim, wantBlock(t), t.dir);
    if (holder && holder !== t && holder.state === 'waiting') edge[t.id] = holder.id;
  });

  var byId = {};
  sim.trains.forEach(function (t) { byId[t.id] = t; });

  Object.keys(edge).forEach(function (start) {
    var path = [];
    var seen = {};
    var cur = start;
    while (cur && edge[cur] && !seen[cur]) {
      seen[cur] = path.length;
      path.push(cur);
      cur = edge[cur];
    }
    if (!cur || seen[cur] === undefined) return;
    var cycle = path.slice(seen[cur]);
    var fresh = cycle.filter(function (id) { return !byId[id].deadlocked; });
    if (!fresh.length) return;
    cycle.forEach(function (id) { byId[id].deadlocked = true; });
    sim.deadlocks += 1;
    var names = cycle.map(function (id) {
      var t = byId[id];
      return id + ' (' + t.cls + ', ' + (t.dir === 1 ? 'eastbound' : 'westbound') +
        ' at ' + STATIONS[t.station] + ')';
    }).join(' and ');
    sim.deadlockMessage = 'DEADLOCK — ' + names + ' are nose-to-nose in the ' +
      'single-track stretch. Each holds the block the other needs, and Dune Halt ' +
      'has no passing loop, so neither can legally move.';
    logEvent(sim, sim.deadlockMessage);
  });
}

function arrive(sim, train) {
  train.station = train.to;
  train.from = null;
  train.to = null;
  train.progress = 0;
  if (train.station === train.dest) {
    train.state = 'completed';
    train.heldBlock = null;
    train.arrival = sim.time;
    train.delay = Math.max(0, sim.time - train.freeFlow);
    if (sim.reservation === train.id) sim.reservation = null;
    logEvent(sim, train.id + ' (' + train.cls + ') completed at ' +
      STATIONS[train.station] + ', delay ' + train.delay.toFixed(1) + ' ticks.');
    return;
  }
  var dwell = CLASS_INFO[train.cls].dwell;
  if (dwell > 0) {
    train.state = 'dwelling';
    train.dwellLeft = dwell;
  } else {
    train.state = 'waiting';
    train.waitSince = sim.time;
    train.waitLogged = false;
  }
}

function stepSimulation(sim, amount) {
  if (sim.finished) return sim;
  var remaining = amount;
  while (remaining > 1e-9 && !sim.finished) {
    var h = Math.min(0.01, remaining);
    remaining -= h;
    sim.time += h;

    sim.trains.forEach(function (t) {
      if (t.state === 'scheduled' && sim.time >= t.depart - 1e-9) {
        t.state = 'waiting';
        t.waitSince = sim.time;
        t.waitLogged = false;
        logEvent(sim, t.id + ' (' + t.cls + ') ready to depart ' +
          STATIONS[t.station] + '.');
      }
    });

    sim.trains.forEach(function (t) {
      if (t.state === 'moving') {
        t.progress += h;
        if (t.progress >= t.duration - 1e-9) arrive(sim, t);
      } else if (t.state === 'dwelling') {
        t.dwellLeft -= h;
        if (t.dwellLeft <= 1e-9) {
          t.state = 'waiting';
          t.waitSince = sim.time;
          t.waitLogged = false;
        }
      }
    });

    grantMoves(sim);
    detectDeadlock(sim);

    sim.trains.forEach(function (t) {
      if (t.state === 'waiting' && !t.waitLogged && !t.deadlocked) {
        var block = wantBlock(t);
        if (!canEnter(sim, t, block)) {
          t.waitLogged = true;
          var why = (sim.policy === 'railway' && isStretchEntry(t, block) &&
                     sim.reservation && sim.reservation !== t.id)
            ? 'route lock held by ' + sim.reservation
            : 'block ahead occupied';
          logEvent(sim, t.id + ' (' + t.cls + ') waiting at a red STOP signal at ' +
            STATIONS[t.station] + ' — ' + why + '.');
        }
      }
    });

    var anyActive = sim.trains.some(function (t) {
      return t.state === 'moving' || t.state === 'dwelling' || t.state === 'scheduled';
    });
    var allDone = sim.trains.every(function (t) { return t.state === 'completed'; });
    if (allDone || (!anyActive && sim.time > 0)) {
      // No train can move: either everything completed, or the rest are
      // stuck behind a deadlock. Terminate honestly instead of looping.
      sim.finished = true;
    }
    if (sim.time >= 200) sim.finished = true;
  }
  return sim;
}

function metrics(sim) {
  var completed = sim.trains.filter(function (t) { return t.state === 'completed'; });
  var meanDelay = completed.length
    ? completed.reduce(function (s, t) { return s + t.delay; }, 0) / completed.length
    : null;
  var stuck = sim.trains.filter(function (t) {
    return t.deadlocked || (sim.finished && t.state === 'waiting');
  }).length;
  return {
    policy: sim.policy,
    time: sim.time,
    completed: completed.length,
    total: sim.trains.length,
    meanDelay: meanDelay,
    deadlocks: sim.deadlocks,
    stuck: stuck,
    waiting: sim.trains.filter(function (t) { return t.state === 'waiting'; }).length,
    finished: sim.finished
  };
}

function runHeadless(policy) {
  var sim = createSimulation(policy);
  while (!sim.finished && sim.time < 200) stepSimulation(sim, 0.05);
  var m = metrics(sim);
  m.trains = sim.trains.map(function (t) {
    return { id: t.id, cls: t.cls, state: t.state, deadlocked: t.deadlocked,
             arrival: t.arrival, delay: t.delay };
  });
  return m;
}

function trainPosition(train) {
  if (train.state === 'moving') {
    var f = Math.min(1, train.progress / train.duration);
    return train.from + (train.to - train.from) * f;
  }
  return train.station;
}

function signalClear(sim, block, dir) {
  if (holderOf(sim, block, dir)) return false;
  if (sim.policy === 'railway' && isSingleTrack(block)) {
    var entryDir = block === 2 ? 1 : -1;
    if (dir === entryDir) {
      if (sim.reservation) return false;
      for (var i = 0; i < SINGLE_TRACK_BLOCKS.length; i++) {
        if (holderOf(sim, SINGLE_TRACK_BLOCKS[i], dir)) return false;
      }
    } else if (!sim.reservation) {
      return false; // mid-stretch signal only clears for the lock holder
    }
  }
  return true;
}

/* ------------------------------------------------------------------ */
/* Browser UI (skipped when loaded headlessly for tests)               */
/* ------------------------------------------------------------------ */

var POLICY_NOTES = {
  fifo: 'FIFO — naive signalling. First train to reach a signal goes first; ' +
    'a train enters the single-track stretch whenever the next block is free, ' +
    'even if an opposing train is about to meet it inside.',
  priority: 'Priority — express beats local beats freight at every signal, ' +
    'with no aging. Still no route locking, so opposing trains can still ' +
    'meet nose-to-nose inside the single-track stretch.',
  railway: 'Railway — timetable thinking plus route locking: a train reserves ' +
    'the whole single-track stretch end-to-end before entering and never ' +
    'enters unless the exit is clear. Class priority ages, so a waiting ' +
    'local eventually outranks a fresh express and cannot starve.'
};

function initDemo() {
  var loading = document.getElementById('loading');
  var board = document.getElementById('board');
  var banner = document.getElementById('status-banner');
  var playBtn = document.getElementById('play-btn');
  var stepBtn = document.getElementById('step-btn');
  var restartBtn = document.getElementById('restart-btn');
  var speedSel = document.getElementById('speed');
  var logEl = document.getElementById('event-log');
  var noteEl = document.getElementById('policy-note');
  var reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  var sim = null;
  var playing = false;
  var results = {}; // policy -> last metrics seen this session

  function currentPolicy() {
    var checked = document.querySelector('input[name="policy"]:checked');
    return checked ? checked.value : 'fifo';
  }

  function reset(policy) {
    sim = createSimulation(policy);
    noteEl.textContent = POLICY_NOTES[policy];
    playing = !reduced;
    updatePlayButton();
    render();
  }

  function updatePlayButton() {
    playBtn.textContent = playing ? 'Pause' : 'Play';
    playBtn.setAttribute('aria-pressed', playing ? 'true' : 'false');
  }

  function stationX(i) { return 90 + i * 137; }
  function posX(pos) { return 90 + pos * 137; }

  function smoothstep(a, b, x) {
    var t = Math.max(0, Math.min(1, (x - a) / (b - a)));
    return t * t * (3 - 2 * t);
  }

  function laneY(pos, dir) {
    var base = dir === 1 ? 168 : 252;
    var centre = dir === 1 ? 190 : 230;
    var into = smoothstep(1.6, 2.4, pos);
    var out = smoothstep(3.6, 4.4, pos);
    var blend = into * (1 - out);
    return base + (centre - base) * blend;
  }

  function esc(s) {
    return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;');
  }

  function renderBoard() {
    var parts = [];
    var x2 = stationX(2), x4 = stationX(4);

    // Single-track stretch highlight.
    parts.push('<rect x="' + x2 + '" y="118" width="' + (x4 - x2) + '" height="184" ' +
      'fill="#f3dfae" stroke="#b07d1e" stroke-width="2" stroke-dasharray="7 5"/>');
    parts.push('<text x="' + ((x2 + x4) / 2) + '" y="112" text-anchor="middle" ' +
      'class="stretch-label">SINGLE-TRACK STRETCH</text>');
    parts.push('<text x="' + ((x2 + x4) / 2) + '" y="318" text-anchor="middle" ' +
      'class="stretch-sub">one train either direction · no passing loop at Dune Halt</text>');

    // Tracks: double-track lanes converge into the single-track stretch.
    function trackPath(dir) {
      var pts = [0, 1.6, 2.4, 3.6, 4.4, 6].map(function (p) {
        return posX(p).toFixed(1) + ',' + laneY(p, dir).toFixed(1);
      });
      return '<polyline points="' + pts.join(' ') + '" fill="none" ' +
        'stroke="#3a423d" stroke-width="4" stroke-linejoin="round"/>';
    }
    parts.push(trackPath(1));
    parts.push(trackPath(-1));
    // Sleepers.
    for (var s = 0; s <= 60; s++) {
      var p = s / 10;
      [1, -1].forEach(function (dir) {
        var y = laneY(p, dir);
        parts.push('<line x1="' + posX(p) + '" y1="' + (y - 7) + '" x2="' + posX(p) +
          '" y2="' + (y + 7) + '" stroke="#8a7a5c" stroke-width="2"/>');
      });
    }

    // Stations.
    STATIONS.forEach(function (name, i) {
      var x = stationX(i);
      parts.push('<line x1="' + x + '" y1="150" x2="' + x + '" y2="270" ' +
        'stroke="#3a423d" stroke-width="2"/>');
      parts.push('<circle cx="' + x + '" cy="210" r="6" fill="#fffdf6" ' +
        'stroke="#1d2521" stroke-width="2"/>');
      parts.push('<text x="' + x + '" y="88" text-anchor="middle" ' +
        'class="station-name">' + esc(name) + '</text>');
      parts.push('<text x="' + x + '" y="340" text-anchor="middle" ' +
        'class="station-sub">station ' + i + '</text>');
    });
    parts.push('<text x="12" y="64" text-anchor="start" ' +
      'class="lane-label">eastbound →</text>');
    parts.push('<text x="988" y="64" text-anchor="end" ' +
      'class="lane-label">← westbound</text>');

    // Signals: colour AND text label (GO / STOP), never colour alone.
    for (var b = 0; b < 6; b++) {
      [[1, stationX(b) + 20, 140], [-1, stationX(b + 1) - 20, 280]].forEach(function (sig) {
        var dir = sig[0], x = sig[1], y = sig[2];
        var clear = signalClear(sim, b, dir);
        var word = clear ? 'GO' : 'STOP';
        var fill = clear ? '#1e7d32' : '#c62828';
        var anchor = dir === 1 ? 'start' : 'end';
        var tx = dir === 1 ? x + 11 : x - 11;
        parts.push('<g class="signal"><circle cx="' + x + '" cy="' + y + '" r="8" ' +
          'fill="' + fill + '" stroke="#1d2521" stroke-width="1.5"/>' +
          '<text x="' + tx + '" y="' + (y + 4) + '" text-anchor="' + anchor + '" ' +
          'class="signal-word" fill="' + fill + '">' + word + '</text></g>');
      });
    }

    // Trains. Queues at one station stack away from the running line.
    var queueIndex = {};
    var visible = sim.trains.filter(function (t) {
      return t.state !== 'scheduled' && t.state !== 'completed';
    });
    visible.slice().sort(function (a, b) {
      return (a.waitSince || 0) - (b.waitSince || 0);
    }).forEach(function (t) {
      if (t.state !== 'waiting') { t._queue = 0; return; }
      var key = t.station + ':' + t.dir;
      queueIndex[key] = (queueIndex[key] || 0) + 1;
      t._queue = queueIndex[key] - 1;
    });

    var fills = { express: '#0f766e', local: '#b45309', freight: '#9a3412' };
    visible.forEach(function (t) {
      var pos = trainPosition(t);
      var x = posX(pos);
      var y = laneY(pos, t.dir) + (t.dir === 1 ? -1 : 1) * (t._queue || 0) * 40;
      var stroke = t.deadlocked ? '#c62828' : '#1d2521';
      var dash = t.deadlocked ? ' stroke-dasharray="5 3"' : '';
      var arrow = t.dir === 1 ? '▶' : '◀';
      parts.push('<g transform="translate(' + x.toFixed(1) + ',' + y.toFixed(1) + ')">' +
        '<rect x="-40" y="-17" width="80" height="34" rx="7" fill="' + fills[t.cls] +
        '" stroke="' + stroke + '" stroke-width="' + (t.deadlocked ? 3.5 : 1.5) + '"' + dash + '/>' +
        '<text x="0" y="-1" text-anchor="middle" class="train-id">' +
        arrow + ' ' + t.id + '</text>' +
        '<text x="0" y="12" text-anchor="middle" class="train-cls">' +
        CLASS_INFO[t.cls].label + '</text>' +
        (t.deadlocked
          ? '<text x="0" y="' + (t.dir === 1 ? -24 : 34) + '" text-anchor="middle" class="deadlock-tag">DEADLOCKED</text>'
          : '') +
        '<title>' + t.id + ' ' + t.cls + ' ' + (t.dir === 1 ? 'eastbound' : 'westbound') +
        ', ' + t.state + (t.deadlocked ? ', deadlocked' : '') + '</title></g>');
    });

    board.innerHTML = parts.join('');
  }

  function render() {
    renderBoard();
    var m = metrics(sim);
    results[sim.policy] = m;

    document.getElementById('c-completed').textContent =
      m.completed + ' of ' + m.total + ' trains completed';
    document.getElementById('c-delay').textContent = m.meanDelay === null
      ? 'no completed trains yet'
      : 'mean delay ' + m.meanDelay.toFixed(1) + ' ticks (completed trains only)';
    document.getElementById('c-deadlocks').textContent =
      m.deadlocks + (m.deadlocks === 1 ? ' deadlock' : ' deadlocks') +
      (m.stuck ? ', ' + m.stuck + ' stuck trains' : '');
    document.getElementById('c-waiting').textContent =
      m.waiting + (m.waiting === 1 ? ' train' : ' trains') + ' waiting at signals';
    document.getElementById('c-clock').textContent =
      'simulation clock ' + sim.time.toFixed(1) + ' ticks · policy ' + sim.policy;

    POLICIES.forEach(function (policy) {
      var row = document.querySelector('tr[data-policy="' + policy + '"]');
      if (!row) return;
      var r = results[policy];
      row.classList.toggle('current', policy === sim.policy);
      row.children[1].textContent = r ? r.completed + ' of ' + r.total : 'not run yet';
      row.children[2].textContent = r
        ? (r.meanDelay === null ? 'none completed' : r.meanDelay.toFixed(1) + ' ticks')
        : '—';
      row.children[3].textContent = r ? String(r.deadlocks) : '—';
    });

    if (sim.deadlockMessage) {
      banner.hidden = false;
      banner.className = 'banner banner-deadlock';
      banner.textContent = sim.deadlockMessage +
        (sim.finished
          ? ' Simulation finished: ' + m.completed + ' of ' + m.total +
            ' trains completed, the rest are stuck. Switch policy to replay the ' +
            'identical demand.'
          : ' Other trains keep moving until they queue behind the deadlock.');
    } else if (sim.finished) {
      banner.hidden = false;
      banner.className = 'banner banner-done';
      banner.textContent = 'Simulation finished — all ' + m.total +
        ' trains completed under the ' + sim.policy + ' policy, mean delay ' +
        (m.meanDelay === null ? 'n/a' : m.meanDelay.toFixed(1) + ' ticks') +
        ', ' + m.deadlocks + ' deadlocks.';
    } else {
      banner.hidden = true;
      banner.textContent = '';
    }

    var last = sim.events.slice(-7).reverse();
    logEl.innerHTML = last.map(function (e) {
      return '<li><span class="log-time">tick ' + e.time.toFixed(1) + '</span> ' +
        esc(e.text) + '</li>';
    }).join('') || '<li>No events yet.</li>';

    board.setAttribute('aria-label',
      'Railway line from Alder to Gale with a single-track stretch between ' +
      'Cinder and Ember. Policy ' + sim.policy + '. ' + m.completed + ' of ' +
      m.total + ' trains completed, ' + m.deadlocks + ' deadlocks, ' +
      m.waiting + ' trains waiting at signals.');
  }

  // Demand list, rendered from the same DEMAND the engine runs.
  document.getElementById('demand-list').innerHTML = DEMAND.map(function (d) {
    var from = d.dir === 1 ? STATIONS[0] : STATIONS[STATIONS.length - 1];
    var to = d.dir === 1 ? STATIONS[STATIONS.length - 1] : STATIONS[0];
    return '<li><strong>' + d.id + '</strong> ' + d.cls + ' · ' + from +
      ' → ' + to + ' · departs tick ' + d.depart.toFixed(1) + '</li>';
  }).join('');

  if (reduced) {
    document.getElementById('reduced-motion-note').hidden = false;
  }

  document.querySelectorAll('input[name="policy"]').forEach(function (radio) {
    radio.addEventListener('change', function () { reset(radio.value); });
  });
  playBtn.addEventListener('click', function () {
    if (sim.finished) { reset(currentPolicy()); return; }
    playing = !playing;
    updatePlayButton();
  });
  stepBtn.addEventListener('click', function () {
    playing = false;
    updatePlayButton();
    stepSimulation(sim, 0.5);
    render();
  });
  restartBtn.addEventListener('click', function () { reset(currentPolicy()); });

  document.addEventListener('keydown', function (e) {
    var tag = (e.target && e.target.tagName) || '';
    if (tag === 'INPUT' && e.target.type !== 'radio') return;
    if (tag === 'SELECT' || tag === 'TEXTAREA') return;
    var key = e.key.toLowerCase();
    if (key === '1' || key === '2' || key === '3') {
      var policy = POLICIES[Number(key) - 1];
      document.querySelector('input[name="policy"][value="' + policy + '"]').checked = true;
      reset(policy);
    } else if (key === 'p') {
      playBtn.click();
    } else if (key === 'r') {
      reset(currentPolicy());
    } else if (key === '.' || key === 'arrowright') {
      e.preventDefault();
      stepBtn.click();
    }
  });

  var lastTs = null;
  var pending = 0; // fixed-size steps: outcome does not depend on frame rate
  function frame(ts) {
    if (lastTs === null) lastTs = ts;
    var dt = Math.min(0.1, (ts - lastTs) / 1000);
    lastTs = ts;
    if (playing && !sim.finished) {
      pending += dt * Number(speedSel.value);
      while (pending >= 0.05 && !sim.finished) {
        stepSimulation(sim, 0.05);
        pending -= 0.05;
      }
      render();
      if (sim.finished) { playing = false; updatePlayButton(); }
    }
    window.requestAnimationFrame(frame);
  }

  reset(currentPolicy());
  loading.hidden = true;
  board.removeAttribute('hidden');
  window.requestAnimationFrame(frame);
}

if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initDemo);
  } else {
    initDemo();
  }
}

if (typeof window !== 'undefined') {
  window.RailwayDemo = {
    DEMAND: DEMAND,
    createSimulation: createSimulation,
    stepSimulation: stepSimulation,
    metrics: metrics,
    runHeadless: runHeadless
  };
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    STATIONS: STATIONS,
    DEMAND: DEMAND,
    POLICIES: POLICIES,
    createSimulation: createSimulation,
    stepSimulation: stepSimulation,
    metrics: metrics,
    runHeadless: runHeadless
  };
}
