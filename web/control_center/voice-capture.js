// Runs on the audio thread: resamples the microphone to mono PCM16 (16 kHz unless asked otherwise) and posts quarter-second chunks.
class Capture extends AudioWorkletProcessor {
  constructor(options) {                        // recognition wants 16 kHz, voice samples 24 kHz
    super();
    this.step = sampleRate / ((options.processorOptions || {}).rate || 16000); this.at = 0; this.out = [];
  }
  process(inputs) {
    const input = inputs[0][0];
    if (!input) return true;
    while (this.at < input.length) {
      // average the source samples this output sample covers, which is enough low-pass for speech
      const from = Math.floor(this.at), to = Math.min(input.length, Math.floor(this.at + this.step) || from + 1);
      let sum = 0;
      for (let i = from; i < to; i++) sum += input[i];
      const v = Math.max(-1, Math.min(1, sum / Math.max(1, to - from)));
      this.out.push(v < 0 ? v * 0x8000 : v * 0x7fff);
      this.at += this.step;
    }
    this.at -= input.length;
    if (this.out.length >= 4000) {
      const chunk = Int16Array.from(this.out.splice(0, 4000));
      this.port.postMessage(chunk.buffer, [chunk.buffer]);
    }
    return true;
  }
}
registerProcessor("oracle-capture", Capture);
