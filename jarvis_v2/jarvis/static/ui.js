const el = id => document.getElementById(id);
async function api(path, body) {
  const options = body === undefined ? {} : { method: "POST",
    headers: {"Content-Type": "application/json", "X-Jarvis-UI": "1"}, body: JSON.stringify(body) };
  const response = await fetch("api/" + path, options);
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(error.error || "Request failed (" + response.status + ")");
  }
  return response.json();
}
function sliders() {
  el("volValue").textContent = Math.round(100 * el("volume").value) + "%";
  el("gainValue").textContent = Number(el("mic_gain").value) + "×";
  el("boostValue").textContent = Number(el("voice_boost_db").value) + " dB";
}
function levels(value) {
  return value?.input_active_rms_dbfs == null ? "—" :
    value.input_active_rms_dbfs + " → " + value.output_active_rms_dbfs + " dBFS RMS";
}
function display(state, initial = false) {
  if (initial) {
    el("voice").replaceChildren(...state.voices.map(v => new Option(v[0].toUpperCase() + v.slice(1), v)));
    for (const [key, value] of Object.entries(state.settings)) el(key).value = value;
    el("host").value = state.host;
    sliders();
  }
  el("api_key").placeholder = state.has_key ? "Saved · enter a new key to replace" : "sk-…";
  el("connection").textContent = state.active ? "In conversation" : state.device ? "Ready" : "Device offline";
  el("connection").dataset.online = Boolean(state.device);
  el("deviceStatus").textContent = state.device || "Disconnected";
  const speaker = state.device_volume;
  el("speakerVolume").textContent = speaker ? (speaker.muted ? "Muted · " : "") +
    Math.round(100 * speaker.level) + "%" : (state.device ? "Unreported" : "—");
  el("cacheStatus").textContent = state.rendering ? "Rendering" : state.cache_loaded ? "On device" :
    state.cache.sha256 ? "Waiting for device" : "Waiting for verified audio";
  const d = state.diagnostics;
  el("greetingLevel").textContent = levels(state.cache.levels);
  el("liveLevel").textContent = levels(d.live_output_levels);
  el("greetingTime").textContent = d.greeting_ms == null ? "—" : d.greeting_ms + " ms";
  el("cloudTime").textContent = d.startup_ms == null ? "—" : d.startup_ms + " ms";
  el("usage").textContent = d.usage ? JSON.stringify(d.usage) : "—";
  el("backendUsage").textContent = d.backend_usage ? JSON.stringify(d.backend_usage.usage) : "—";
  const trials = d.recent_wakes || [];
  el("wakeHistory").hidden = trials.length === 0;
  el("trials").replaceChildren(...trials.slice().reverse().map(trial => {
    const row = document.createElement("li");
    const wake = trial.greeting_ms == null ? "Wake timing unavailable" : trial.greeting_ms + " ms to speaker";
    const overlap = ((trial.mic_samples_during_playback || 0) / 16000).toFixed(1);
    row.textContent = wake + " · " + overlap + " s of mic during playback · " + trial.reason;
    if (typeof trial.native_timer_available === "boolean") {
      row.textContent += trial.native_timer_available ? " · native timers available" : " · native timers unavailable";
    }
    if (Array.isArray(trial.tools)) {
      const calls = trial.tools.map(tool => tool.name + " (" + tool.status + ")").join(", ");
      row.textContent += " · " + (trial.delegations || 0) + " backend handoffs · " + (calls || "no tool selected");
    }
    return row;
  }));
  el("problem").textContent = state.render_error || d.last_error || d.device_error || "";
  el("retry").hidden = !state.has_key || state.rendering || (!state.render_error && Boolean(state.cache.sha256));
}
async function devices() {
  try {
    const list = await api("devices");
    const selected = el("device_id").value;
    el("device_id").replaceChildren(new Option(list.length ? "Choose a Voice PE" : "Add the PE in ESPHome first", ""),
      ...list.map(d => new Option(d.name + " · " + d.mac, d.id)));
    el("device_id").value = list.some(d => d.id === selected) ? selected : "";
  } catch (error) { el("pairMessage").textContent = error.message; }
}
el("volume").addEventListener("input", sliders);
el("mic_gain").addEventListener("input", sliders);
el("voice_boost_db").addEventListener("input", sliders);
el("refresh").addEventListener("click", devices);
el("settings").addEventListener("submit", async event => {
  event.preventDefault();
  const values = Object.fromEntries(new FormData(event.target));
  for (const name of ["volume", "mic_gain", "idle_timeout", "voice_boost_db"]) values[name] = Number(values[name]);
  if (!values.api_key) delete values.api_key;
  el("save").disabled = true;
  try { display(await api("settings", values)); el("api_key").value = ""; el("saved").textContent = "Saved"; }
  catch (error) { el("saved").textContent = error.message; }
  finally { el("save").disabled = false; }
});
el("pairing").addEventListener("submit", async event => {
  event.preventDefault();
  const button = event.submitter; button.disabled = true;
  el("pairMessage").textContent = "Pairing over ESPHome…";
  try { el("pairMessage").textContent = (await api("pair", {
    device_id: el("device_id").value, host: el("host").value, port: Number(el("port").value) })).message; }
  catch (error) { el("pairMessage").textContent = error.message; }
  finally { button.disabled = false; }
});
el("retry").addEventListener("click", async () => {
  try { display(await api("greeting", {})); } catch (error) { el("problem").textContent = error.message; }
});
let first = true;
async function refresh() {
  try { display(await api("state"), first); first = false; }
  catch (error) { el("connection").textContent = "App unavailable"; el("problem").textContent = error.message; }
  finally { setTimeout(refresh, 2500); }
}
refresh();
devices();
