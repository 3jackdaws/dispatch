/* The phone's microphone, for phone.js: an AudioWorklet that takes the device's samples (44.1 or 48 kHz, whatever the
 * phone captures at), resamples them to 16 kHz by linear interpolation, and posts blocks of 2560 samples (160 ms) as
 * 16-bit little-endian PCM. The voice agent's pipeline reads blocks of exactly this size (voice_agent/audio.py IN_BLOCK).
 *
 * The position of each output sample is kept in input-sample time across the blocks the worklet is given, so the
 * resampling has no seams. The previous block's last sample is kept for the one interpolation that spans two blocks.
 */
class PhoneMic extends AudioWorkletProcessor {
  constructor() {
    super();
    this.step = sampleRate / 16000; // input samples per output sample
    this.next = 0; // absolute position (in input samples) of the next output sample
    this.abs = 0; // absolute index of the first sample of the block being processed
    this.prev = 0; // the sample before this block (absolute index this.abs - 1)
    this.out = new Int16Array(2560);
    this.n = 0;
  }

  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch || ch.length === 0) return true;
    const a0 = this.abs;
    const len = ch.length;
    while (this.next < a0 + len - 1) {
      const i = Math.floor(this.next);
      const f = this.next - i;
      const s0 = i < a0 ? this.prev : ch[i - a0];
      const s1 = ch[i + 1 - a0];
      this.emit(s0 + (s1 - s0) * f);
      this.next += this.step;
    }
    this.prev = ch[len - 1];
    this.abs = a0 + len;
    return true;
  }

  emit(v) {
    this.out[this.n++] = Math.max(-32768, Math.min(32767, Math.round(v * 32767)));
    if (this.n === this.out.length) {
      const block = this.out.slice(0); // a copy, so the next block can fill this one
      this.port.postMessage(block.buffer, [block.buffer]);
      this.n = 0;
    }
  }
}

registerProcessor('mic-worklet', PhoneMic);
