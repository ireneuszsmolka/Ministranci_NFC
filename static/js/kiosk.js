(() => {
  const eventView = document.getElementById('event-view');
  const scanView = document.getElementById('scan-view');
  const eventList = document.getElementById('event-list');
  const selectedTitle = document.getElementById('selected-title');
  const selectedTime = document.getElementById('selected-time');
  const scanMessage = document.getElementById('scan-message');
  const scanResult = document.getElementById('scan-result');
  let selectedEvent = null;
  let refreshHandle = null;
  let resetHandle = null;
  let scanPollHandle = null;
  let lastScanId = 0;

  function eventCard(event) {
    const card = document.createElement('article');
    card.className = 'kiosk-event-card';
    const icon = document.createElement('div');
    icon.className = 'event-symbol';
    icon.textContent = /msza|liturg|nabożeń/i.test(event.title) ? '✝' : '♟';
    const info = document.createElement('div');
    info.className = 'event-info';
    const title = document.createElement('h2');
    title.textContent = event.title;
    const time = document.createElement('p');
    time.textContent = `${event.date} · ${event.time}`;
    info.append(title, time);
    const button = document.createElement('button');
    button.className = 'kiosk-select-button';
    button.type = 'button';
    button.textContent = 'Wybieram to wydarzenie  ›';
    button.addEventListener('click', () => chooseEvent(event));
    card.append(icon, info, button);
    return card;
  }

  async function loadEvents() {
    try {
      const response = await fetch('/api/events/open', {cache: 'no-store'});
      const data = await response.json();
      eventList.replaceChildren();
      const refreshNote = document.getElementById('event-refresh-note');
      if (!data.events.length) {
        const empty = document.createElement('div');
        empty.className = 'kiosk-empty';
        empty.textContent = 'Obecnie nie trwa rejestracja obecności.';
        eventList.append(empty);
        if (refreshNote) refreshNote.hidden = true;
      } else {
        data.events.forEach(event => eventList.append(eventCard(event)));
        if (refreshNote) refreshNote.hidden = false;
      }
    } catch (_) {
      eventList.textContent = 'Brak połączenia z systemem. Ponawiam próbę…';
    }
  }

  async function chooseEvent(event) {
    try {
      const response = await fetch('/api/kiosk/select', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({service_id: event.id})
      });
      const selection = await response.json();
      if (!response.ok || !selection.ok) {
        await loadEvents();
        return;
      }
      selectedEvent = event;
      selectedTitle.textContent = event.title;
      selectedTime.textContent = `${event.date} · ${event.time}`;
      scanMessage.textContent = 'Oczekiwanie na kartę…';
      scanResult.hidden = true;
      eventView.hidden = true;
      scanView.hidden = false;
      if (refreshHandle) clearInterval(refreshHandle);
      if (scanPollHandle) clearInterval(scanPollHandle);
      scanPollHandle = setInterval(pollReader, 650);
    } catch (_) {
      eventList.textContent = 'Nie udało się wybrać wydarzenia. Spróbuj ponownie.';
    }
  }

  async function pollReader() {
    if (!selectedEvent) return;
    try {
      const response = await fetch(`/api/kiosk/last-scan?after=${lastScanId}`, {cache: 'no-store'});
      const data = await response.json();
      if (!data.scan) return;
      lastScanId = data.scan.id;
      const result = data.scan.result;
      scanResult.hidden = false;
      scanResult.className = `scan-result ${result.ok ? 'success' : 'warning'}`;
      scanResult.textContent = result.message || 'Odczytano kartę.';
      scanMessage.textContent = result.ok ? 'Obecność zapisana' : 'Sprawdź kartę';
      if (resetHandle) clearTimeout(resetHandle);
      resetHandle = setTimeout(returnToEvents, result.ok ? 3000 : 4500);
    } catch (_) { /* kolejna próba nastąpi przy następnym odpytywaniu */ }
  }

  function returnToEvents() {
    selectedEvent = null;
    scanView.hidden = true;
    eventView.hidden = false;
    if (resetHandle) clearTimeout(resetHandle);
    if (scanPollHandle) clearInterval(scanPollHandle);
    fetch('/api/kiosk/select', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({service_id:null})}).catch(()=>{});
    loadEvents();
    refreshHandle = setInterval(loadEvents, 15000);
  }

  document.getElementById('back-to-events').addEventListener('click', returnToEvents);

  // The NFC reader/simulator posts the card UID and the selected event ID here.
  // The physical RC522 service can use this same API contract.
  window.ministranciNfcScan = async (uid) => {
    if (!selectedEvent) return;
    scanMessage.textContent = 'Odczytano kartę. Sprawdzam…';
    try {
      const response = await fetch('/api/reader/scan', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({uid})
      });
      const result = await response.json();
      scanResult.hidden = false;
      scanResult.className = `scan-result ${result.ok ? 'success' : 'warning'}`;
      scanResult.textContent = result.message || 'Nie udało się zarejestrować obecności.';
      scanMessage.textContent = result.ok ? 'Obecność zapisana' : 'Nie udało się zapisać obecności';
      if (resetHandle) clearTimeout(resetHandle);
      resetHandle = setTimeout(returnToEvents, result.ok ? 3000 : 4500);
    } catch (_) {
      scanMessage.textContent = 'Błąd połączenia z systemem.';
    }
  };

  loadEvents();
  refreshHandle = setInterval(loadEvents, 15000);
})();
