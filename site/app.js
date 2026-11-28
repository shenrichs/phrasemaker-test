const form = document.querySelector("form");
const fileInput = document.querySelector("#file");
const button = form.querySelector("button");
const status = document.querySelector("#status");
const download = document.querySelector("#download");
const beatSlider = document.querySelector("#beat-unit");
const beatUnits = ["eighth", "quarter", "dotted-quarter", "half"];
const beatLabels = ["Eighth note", "Quarter note", "Dotted quarter note", "Half note"];
let worker;
let outputUrl;

function updateBeatLabel() {
  const label = beatLabels[beatSlider.valueAsNumber];
  document.querySelector("#beat-value").value = label;
  beatSlider.setAttribute("aria-valuetext", label);
}

beatSlider.addEventListener("input", updateBeatLabel);
updateBeatLabel();

function finish(message) {
  status.textContent = message;
  button.disabled = false;
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (outputUrl) URL.revokeObjectURL(outputUrl);
  download.hidden = true;

  const settings = new FormData(form);
  const text = settings.get("breaks").trim();
  const breaks = text ? text.split(",").map((value) => value.trim()) : [];
  if (breaks.some((value) => !/^\d+$/.test(value) || Number(value) < 2 ||
      !Number.isSafeInteger(Number(value)))) {
    finish("Enter section starts as comma-separated whole measure numbers starting at 2.");
    return;
  }

  const file = fileInput.files[0];
  const filename = file.name.replace(/\.(mid|midi)$/i, "") + " - phrased.mid";
  button.disabled = true;
  status.textContent = "Processing MIDI…";
  try {
    if (!worker) worker = new Worker("./worker.js");
    worker.onmessage = ({ data }) => {
      if (data.error) {
        finish(data.error);
        return;
      }
      outputUrl = URL.createObjectURL(new Blob([data.midi], { type: "audio/midi" }));
      download.href = outputUrl;
      download.download = filename;
      download.hidden = false;
      finish("Your MIDI is ready.");
    };
    worker.onerror = () => {
      worker.terminate();
      worker = undefined;
      finish("The MIDI processor could not start. Please try again.");
    };
    const midi = await file.arrayBuffer();
    worker.postMessage({
      midi,
      breaks: breaks.map(Number),
      velocity: Number(settings.get("velocity")),
      tempo: Number(settings.get("tempo")),
      gain: Number(settings.get("gain")),
      windowWidth: Number(settings.get("windowWidth")),
      beatUnit: beatUnits[beatSlider.valueAsNumber],
    }, [midi]);
  } catch (error) {
    finish(error.message);
  }
});
