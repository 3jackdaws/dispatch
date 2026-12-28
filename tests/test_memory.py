import contextlib
import ctypes
import sys
import threading
import types
import unittest
from unittest import mock

import mlx.core as mx
import numpy as np

from dispatch import memory, tts
from dispatch.voice import parakeet, pipeline, transcriber


class Stop(Exception):
    pass


class MlxCacheLimit(unittest.TestCase):
    """MLX's cache is unlimited in practice (91 GB on a 96 GB Mac), so each model's loader limits it first."""

    def setUp(self):
        before = mx.set_cache_limit(1 << 40)
        self.addCleanup(mx.set_cache_limit, before)

    def limit(self):
        now = mx.set_cache_limit(1 << 40)
        mx.set_cache_limit(now)
        return now

    def loader(self, seen):
        def load(*_):
            seen.append(self.limit())
            raise Stop
        return load

    def test_kokoro_loads_with_the_limit_set(self):
        seen = []
        utils = types.SimpleNamespace(load_model=self.loader(seen))
        t = tts.TTS(None, mute=True)
        with mock.patch.dict(sys.modules, {"mlx_audio.tts.utils": utils}), mock.patch.object(tts.log, "exception"):
            t._gen_loop()
        self.assertIsInstance(t.load_error, Stop)
        self.assertEqual(seen, [memory.MLX_CACHE_LIMIT])

    def test_parakeet_loads_with_the_limit_set(self):
        seen = []
        with mock.patch.dict(sys.modules, {"parakeet_mlx": types.SimpleNamespace(from_pretrained=self.loader(seen))}):
            with self.assertRaises(Stop):
                parakeet.ParakeetTranscriber()
        self.assertEqual(seen, [memory.MLX_CACHE_LIMIT])

    def test_the_limit_holds_for_buffers_made_on_another_thread(self):
        with mock.patch.object(memory, "MLX_CACHE_LIMIT", 1 << 20):
            memory.limit_mlx_cache()

        def work():
            for n in range(1, 40):  # a new size each time: nothing in the cache fits, so unlimited it would keep them all
                mx.eval(mx.zeros((n * 100_000,)) + 1)
        th = threading.Thread(target=work)
        mx.clear_cache()
        th.start()
        th.join()
        self.assertLess(mx.get_cache_memory(), 40 * 400_000)  # the limit plus at most the last buffers; all: 312 MB
        mx.clear_cache()


class CanaryMemory(unittest.TestCase):
    """What keeps Canary's memory flat (see transcriber.py): few clip lengths, and an autorelease pool per call."""

    def canary(self):
        seen = []

        class Model:
            tokenizer = types.SimpleNamespace(ids_to_text=lambda ids: " heard ")

            def generate(self, audios, audio_lens, **_):
                seen.append((audios.shape[1], int(audio_lens[0])))
                return transcriber.torch.zeros((1, 1))
        c = transcriber.CanaryTranscriber.__new__(transcriber.CanaryTranscriber)
        c.model, c.device, c.prompt = Model(), transcriber.torch.device("cpu"), []
        return c, seen

    def test_phrases_of_any_length_reach_the_model_in_few_lengths(self):
        c, seen = self.canary()
        for blocks in range(2, 189):  # the pipeline's clips: whole 160 ms blocks, up to 30 s
            self.assertEqual(c.transcribe(np.ones(blocks * 2560, np.float32)), "heard")
        self.assertEqual(len(set(seen)), 12)
        self.assertLessEqual(max(seen)[0], 40 * 16000)  # the longest the model was trained on
        self.assertTrue(all(shape == length for shape, length in seen))

    def test_padding_is_silence_after_the_audio(self):
        audio = np.ones(50_000, np.float32)
        out = transcriber.padded(audio)
        self.assertEqual((out.size, out.dtype), (81_920, np.float32))
        self.assertTrue((out[:50_000] == 1).all() and (out[50_000:] == 0).all())
        self.assertEqual(transcriber.padded(out).size, out.size)

    def test_a_call_runs_in_an_autorelease_pool_that_ends_even_when_it_fails(self):
        c, _ = self.canary()
        steps = []

        @contextlib.contextmanager
        def pool():
            steps.append("start")
            try:
                yield
            finally:
                steps.append("end")

        def generate(**_):
            steps.append("generate")
            raise Stop
        c.model.generate = generate
        with mock.patch.object(transcriber, "autorelease_pool", pool), self.assertRaises(Stop):
            c.transcribe(np.ones(16000, np.float32))
        self.assertEqual(steps, ["start", "generate", "end"])

    @unittest.skipUnless(sys.platform == "darwin", "macOS only")
    def test_the_pool_frees_what_was_autoreleased_in_it(self):
        objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        ctypes.CDLL("/System/Library/Frameworks/Foundation.framework/Foundation")
        objc.objc_getClass.restype = objc.sel_registerName.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = objc.sel_registerName.argtypes = [ctypes.c_char_p]
        send = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        for f in (objc.objc_initWeak, objc.objc_loadWeakRetained, objc.objc_autorelease):
            f.restype = ctypes.c_void_p
        objc.objc_initWeak.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        objc.objc_loadWeakRetained.argtypes = objc.objc_autorelease.argtypes = [ctypes.c_void_p]
        weak = ctypes.c_void_p()
        with transcriber.autorelease_pool():
            obj = send(objc.objc_getClass(b"NSObject"), objc.sel_registerName(b"new"))
            objc.objc_initWeak(ctypes.byref(weak), obj)
            objc.objc_autorelease(obj)
            self.assertIsNotNone(weak.value)
        self.assertIsNone(objc.objc_loadWeakRetained(ctypes.byref(weak)))


class DetectorMemory(unittest.TestCase):
    def test_the_voice_detector_keeps_no_history_of_the_blocks_it_heard(self):
        torch = transcriber.torch

        class Detector:  # keeps state between frames, as Silero does, with weights that would record a history
            weight, state = torch.ones(1, requires_grad=True), torch.zeros(1)

            def __call__(self, frame, rate):
                self.state = self.state * self.weight + frame.max()
                return torch.sigmoid(self.state)
        vi = pipeline.VoiceInput.__new__(pipeline.VoiceInput)
        vi.torch, vi.vad, vi.vad_peak = torch, Detector(), 0.0
        vi.args = types.SimpleNamespace(vad_threshold=0.6)
        self.assertFalse(vi.is_speech(np.zeros(pipeline.BLOCK, np.float32)))
        self.assertTrue(vi.is_speech(np.ones(pipeline.BLOCK, np.float32)))
        self.assertIsNone(vi.vad.state.grad_fn)


class MemoryLog(unittest.TestCase):
    def test_the_footprint_is_this_process(self):
        self.assertGreater(memory.footprint(), 10 << 20)
        self.assertLess(memory.footprint(), 64 << 30)

    def test_usage_has_mlx_once_it_is_loaded(self):
        now = memory.usage()
        self.assertIn("MLX active", now)
        self.assertIn("MLX cache", now)
        with mock.patch.dict(sys.modules):
            sys.modules.pop("mlx.core"), sys.modules.pop("torch", None)
            self.assertEqual(list(memory.usage()), ["footprint"])
            self.assertNotIn("mlx.core", sys.modules)

    def test_a_warning_only_over_the_threshold(self):
        for gb, level in ((12, "INFO"), (21, "WARNING")):
            with mock.patch.object(memory, "footprint", return_value=gb << 30), self.assertLogs(memory.log) as got:
                memory.log_usage()
            self.assertEqual([r.levelname for r in got.records], [level])
            self.assertIn(f"footprint {gb}.0 GB, MLX active", got.output[0])


if __name__ == "__main__":
    unittest.main()
