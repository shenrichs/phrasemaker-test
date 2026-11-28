const runtimeUrl = "https://cdn.jsdelivr.net/pyodide/v0.27.7/full/";
let runtime;

async function loadRuntime() {
  importScripts(runtimeUrl + "pyodide.js");
  const python = await loadPyodide({ indexURL: runtimeUrl });
  for (const filename of ["phrasing.py", "export_midi.py"]) {
    const response = await fetch(filename);
    if (!response.ok) throw new Error("Could not load " + filename);
    python.FS.writeFile(filename, await response.text());
  }
  return python;
}

self.onmessage = async ({ data }) => {
  try {
    runtime ??= loadRuntime().catch((error) => {
      runtime = undefined;
      throw error;
    });
    const python = await runtime;
    const scope = python.toPy(new Map(Object.entries({ ...data, midi: new Uint8Array(data.midi) })));
    try {
      const output = python.runPython(`
from export_midi import shape_midi

try:
    result = shape_midi(bytes(midi), tempo_gain=gain, section_breaks=tuple(breaks),
                        initial_tempo=tempo, initial_velocity=velocity,
                        scan_window_width=windowWidth, time_signature=timeSignature)
except (AssertionError, IndexError, OverflowError, ZeroDivisionError):
    result = "Choose a valid Format 1 MIDI file."
except ValueError as error:
    result = str(error)
result
`, { globals: scope });
      if (typeof output === "string") {
        self.postMessage({ error: output });
      } else {
        try {
          const midi = new Uint8Array(output.toJs());
          self.postMessage({ midi }, [midi.buffer]);
        } finally {
          output.destroy();
        }
      }
    } finally {
      scope.destroy();
    }
  } catch (error) {
    self.postMessage({ error: error.message });
  }
};
