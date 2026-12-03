// Contrôle d'entrée : lecture du code QR par la caméra, ou saisie manuelle.
(function () {
  var video = document.getElementById('video');
  var idle = document.getElementById('idle');
  var frame = document.getElementById('frame');
  var startButton = document.getElementById('start');
  var note = document.getElementById('cam-note');
  var result = document.getElementById('result');
  var manual = document.getElementById('manual');
  var codeInput = document.getElementById('code');
  var eventId = document.getElementById('event-id');
  var entered = document.getElementById('entered');
  var sold = document.getElementById('sold');
  if (!result || !eventId) return;

  var csrf = document.querySelector('meta[name="csrf"]').getAttribute('content');
  var stream = null;
  var detector = null;
  var jsQRReady = false;
  var canvas = document.createElement('canvas');
  var context = canvas.getContext('2d', { willReadFrequently: true });
  var busy = false;
  var lastCode = '';
  var lastAt = 0;
  var audio = null;

  function beep(kind) {
    try {
      audio = audio || new (window.AudioContext || window.webkitAudioContext)();
      var osc = audio.createOscillator();
      var gain = audio.createGain();
      osc.connect(gain);
      gain.connect(audio.destination);
      osc.frequency.value = kind === 'ok' ? 880 : 220;
      gain.gain.value = 0.15;
      osc.start();
      osc.stop(audio.currentTime + (kind === 'ok' ? 0.15 : 0.45));
    } catch (e) { /* le son est un confort, pas une obligation */ }
    if (navigator.vibrate) navigator.vibrate(kind === 'ok' ? 80 : [120, 80, 120]);
  }

  function show(kind, title, lines) {
    result.className = 'result ' + kind;
    result.textContent = '';
    var strong = document.createElement('strong');
    strong.textContent = title;
    result.appendChild(strong);
    (lines || []).forEach(function (text) {
      var span = document.createElement('span');
      span.textContent = text;
      result.appendChild(span);
    });
  }

  function describe(data) {
    var who = [];
    if (data.category) who.push(data.category);
    if (data.buyer) who.push(data.buyer);
    var line = who.join(' · ');
    var code = data.code || '';
    switch (data.status) {
      case 'ok':
        show('ok', 'Billet valide', [line, code]);
        beep('ok');
        break;
      case 'used':
        show('used', 'Billet déjà utilisé', ['Scanné le ' + (data.used_at || ''), line, code]);
        beep('bad');
        break;
      case 'wrong_event':
        show('bad', 'Autre concert', ['Ce billet est pour : ' + (data.event || ''), code]);
        beep('bad');
        break;
      case 'unknown':
        show('bad', 'Billet inconnu', ['Ce code n\'appartient à aucun billet.', code]);
        beep('bad');
        break;
      default:
        show('bad', 'Code illisible', ['Ce n\'est pas un code Safe Billet.']);
        beep('bad');
    }
    if (typeof data.entered === 'number') { entered.textContent = data.entered; sold.textContent = data.sold; }
  }

  function send(code) {
    if (busy) return;
    busy = true;
    fetch('/admin/api/scan', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      credentials: 'same-origin',
      body: JSON.stringify({ code: code, event_id: parseInt(eventId.value, 10) })
    }).then(function (response) {
      if (response.status === 401) { window.location.href = '/admin/connexion'; throw new Error('401'); }
      return response.json();
    }).then(describe).catch(function (error) {
      if (String(error.message) !== '401') {
        show('bad', 'Pas de connexion', ['Le billet n\'a pas été vérifié. Réessaie.']);
        beep('bad');
      }
    }).then(function () { busy = false; });
  }

  manual.addEventListener('submit', function (event) {
    event.preventDefault();
    var value = codeInput.value.trim();
    if (!value) return;
    send(value);
    codeInput.value = '';
    codeInput.focus();
  });

  function onCode(code) {
    var now = Date.now();
    if (code === lastCode && now - lastAt < 4000) return; // évite de re-scanner le même billet
    lastCode = code;
    lastAt = now;
    send(code);
  }

  function loadJsQR(callback) {
    if (window.jsQR) { jsQRReady = true; callback(); return; }
    var script = document.createElement('script');
    script.src = 'https://cdnjs.cloudflare.com/ajax/libs/jsQR/1.4.0/jsQR.min.js';
    script.onload = function () { jsQRReady = !!window.jsQR; callback(); };
    script.onerror = function () { callback(); };
    document.head.appendChild(script);
  }

  function tick() {
    if (!stream) return;
    if (video.readyState >= 2 && !busy) {
      if (detector) {
        detector.detect(video).then(function (codes) {
          if (codes && codes.length) onCode(codes[0].rawValue);
        }).catch(function () {});
      } else if (jsQRReady) {
        var w = video.videoWidth, h = video.videoHeight;
        if (w && h) {
          var scale = Math.min(1, 640 / w);
          canvas.width = Math.round(w * scale);
          canvas.height = Math.round(h * scale);
          context.drawImage(video, 0, 0, canvas.width, canvas.height);
          var data = context.getImageData(0, 0, canvas.width, canvas.height);
          var code = window.jsQR(data.data, canvas.width, canvas.height, { inversionAttempts: 'dontInvert' });
          if (code && code.data) onCode(code.data);
        }
      }
    }
    setTimeout(function () { window.requestAnimationFrame(tick); }, 160);
  }

  function begin() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      note.textContent = 'Caméra indisponible ici (il faut une adresse https). Utilise la saisie manuelle.';
      return;
    }
    navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: 'environment' } }, audio: false })
      .then(function (s) {
        stream = s;
        video.srcObject = s;
        video.hidden = false;
        frame.hidden = false;
        idle.hidden = true;
        return video.play();
      })
      .then(function () {
        if ('BarcodeDetector' in window) {
          detector = new window.BarcodeDetector({ formats: ['qr_code'] });
          tick();
        } else {
          loadJsQR(function () {
            if (!jsQRReady) {
              note.textContent = 'Lecteur de QR indisponible. Utilise la saisie manuelle.';
            }
            tick();
          });
        }
      })
      .catch(function () {
        idle.hidden = false;
        note.textContent = 'Accès à la caméra refusé. Autorise-le dans le navigateur ou utilise la saisie manuelle.';
      });
  }

  startButton.addEventListener('click', begin);
  window.addEventListener('pagehide', function () {
    if (stream) stream.getTracks().forEach(function (track) { track.stop(); });
  });
})();
