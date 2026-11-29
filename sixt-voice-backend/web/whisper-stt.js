import { env, pipeline } from "https://cdn.jsdelivr.net/npm/@huggingface/transformers@3.8.1/+esm";

const MODEL = "onnx-community/whisper-base";
const LANGUAGES = { en: "english", de: "german", fr: "french" };

env.allowLocalModels = false;
env.useBrowserCache = true;

let transcriberPromise;

function reportProgress(onProgress, device) {
  return (event) => {
    if (event.status === "progress" && Number.isFinite(event.progress)) {
      const file = (event.file || event.name || "model").split("/").pop();
      onProgress(`Downloading Whisper ${file}: ${Math.round(event.progress)}% (${device}).`);
    } else if (event.status === "done") {
      onProgress("Whisper model downloaded. Preparing local speech recognition...");
    }
  };
}

async function createTranscriber(onProgress) {
  const options = (device, dtype) => ({
    device,
    dtype,
    progress_callback: reportProgress(onProgress, device),
  });

  if (navigator.gpu) {
    try {
      const adapter = await navigator.gpu.requestAdapter();
      if (adapter) {
        onProgress("Loading Whisper on your GPU...");
        return await pipeline(
          "automatic-speech-recognition",
          MODEL,
          options("webgpu", "fp16"),
        );
      }
    } catch (error) {
      console.warn("Whisper WebGPU unavailable; trying WASM:", error);
    }
  }

  onProgress("Loading Whisper on your CPU...");
  return pipeline(
    "automatic-speech-recognition",
    MODEL,
    options("wasm", "q8"),
  );
}

export function load(onProgress = () => {}) {
  if (!transcriberPromise) {
    transcriberPromise = createTranscriber(onProgress).catch((error) => {
      transcriberPromise = null;
      throw error;
    });
  }
  return transcriberPromise;
}

export async function transcribe(audio, language, onProgress = () => {}) {
  const model = await load(onProgress);
  const result = await model(audio, {
    language: LANGUAGES[language] || LANGUAGES.en,
    task: "transcribe",
  });
  return result;
}
