
"""
BOY Audio Engine 2.0
MP3/WAV/OGG decoder and PCM streaming engine.
Requires FFmpeg executable.
"""

import os
import shutil
import subprocess
import tempfile
import threading
import urllib.request
import array
import time

__version__ = "2.0.0"


class BOYError(Exception):
    pass


class DownloadError(BOYError):
    pass


class DecodeError(BOYError):
    pass


class PlaybackError(BOYError):
    pass


class Downloader:

    @staticmethod
    def download(url, max_size=50 * 1024 * 1024,
                 timeout=45):

        if not url.startswith(("http://", "https://")):
            raise DownloadError("Invalid URL")

        fd, path = tempfile.mkstemp(suffix=".audio")
        os.close(fd)

        total = 0

        try:
            request = urllib.request.Request(
                url,
                headers={"User-Agent": "BOY-Audio-Engine/2.0"}
            )

            with urllib.request.urlopen(
                request, timeout=timeout
            ) as response:

                length = response.headers.get("Content-Length")

                if length and int(length) > max_size:
                    raise DownloadError("File too large")

                with open(path, "wb") as file:

                    while True:
                        chunk = response.read(65536)

                        if not chunk:
                            break

                        total += len(chunk)

                        if total > max_size:
                            raise DownloadError("File too large")

                        file.write(chunk)

            if total == 0:
                raise DownloadError("Empty file")

            return path

        except Exception as error:

            if os.path.exists(path):
                os.remove(path)

            if isinstance(error, DownloadError):
                raise

            raise DownloadError(str(error))


class Decoder:

    def __init__(self):

        self.ffmpeg = shutil.which("ffmpeg")

        if not self.ffmpeg:
            raise BOYError(
                "FFmpeg not installed. Run: pkg install ffmpeg"
            )

    def decode(self, path, rate=48000,
               channels=2, chunk_ms=20):

        if not os.path.isfile(path):
            raise DecodeError("Audio file not found")

        if channels not in (1, 2):
            raise ValueError("Channels must be 1 or 2")

        if not 8000 <= rate <= 192000:
            raise ValueError("Invalid sample rate")

        if not 5 <= chunk_ms <= 200:
            raise ValueError("Invalid chunk size")

        command = [
            self.ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-loglevel", "error",
            "-i", path,
            "-vn",
            "-f", "s16le",
            "-acodec", "pcm_s16le",
            "-ar", str(rate),
            "-ac", str(channels),
            "pipe:1"
        ]

        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE
        )

        chunk_size = int(
            rate * channels * 2 * chunk_ms / 1000
        )

        try:

            while True:

                data = process.stdout.read(chunk_size)

                if not data:
                    break

                yield data

            error = process.stderr.read().decode(
                "utf-8", "replace"
            )

            code = process.wait()

            if code != 0:
                raise DecodeError(error or "FFmpeg error")

        finally:

            if process.poll() is None:
                process.kill()
                process.wait()

            process.stdout.close()
            process.stderr.close()

    def duration(self, path):

        ffprobe = shutil.which("ffprobe")

        if not ffprobe:
            return None

        try:

            result = subprocess.run(
                [
                    ffprobe,
                    "-v", "error",
                    "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1",
                    path
                ],
                capture_output=True,
                text=True,
                timeout=15
            )

            if result.returncode == 0:
                return float(result.stdout.strip())

        except Exception:
            pass

        return None


class Processor:

    @staticmethod
    def volume(data, value):

        value = max(0.0, min(2.0, float(value)))

        if value == 1:
            return data

        samples = array.array("h")
        samples.frombytes(data[:len(data) - len(data) % 2])

        for i in range(len(samples)):

            sample = int(samples[i] * value)

            samples[i] = max(
                -32768,
                min(32767, sample)
            )

        return samples.tobytes()


class Player:

    def __init__(self, decoder):

        self.decoder = decoder
        self.jobs = {}
        self.lock = threading.RLock()

    def _get(self, group):

        with self.lock:
            return self.jobs.get(group)

    def play(
        self,
        source,
        sink,
        group="default",
        rate=48000,
        channels=2,
        chunk_ms=20,
        volume=1.0,
        on_finish=None,
        on_error=None
    ):

        if not callable(sink):
            raise TypeError("sink must be callable")

        self.stop(group)

        temporary = False
        path = str(source)

        if path.startswith(("http://", "https://")):

            path = Downloader.download(path)
            temporary = True

        if not os.path.isfile(path):
            raise PlaybackError("Audio file not found")

        job = {
            "stop": threading.Event(),
            "pause": threading.Event(),
            "done": threading.Event(),
            "state": "starting",
            "volume": max(0.0, min(2.0, float(volume))),
            "error": None,
            "path": path
        }

        job["pause"].set()

        with self.lock:
            self.jobs[group] = job

        def worker():

            try:

                job["state"] = "playing"

                for pcm in self.decoder.decode(
                    path, rate, channels, chunk_ms
                ):

                    if job["stop"].is_set():
                        break

                    job["pause"].wait()

                    if job["stop"].is_set():
                        break

                    pcm = Processor.volume(
                        pcm, job["volume"]
                    )

                    sink(pcm, rate, channels, 2)

                if job["stop"].is_set():

                    job["state"] = "stopped"

                else:

                    job["state"] = "finished"

                    if on_finish:
                        on_finish()

            except Exception as error:

                job["error"] = str(error)
                job["state"] = "error"

                if on_error:
                    try:
                        on_error(error)
                    except Exception:
                        pass

            finally:

                job["done"].set()

                if temporary:
                    try:
                        os.remove(path)
                    except OSError:
                        pass

        thread = threading.Thread(
            target=worker,
            daemon=True,
            name="BOY-" + str(group)
        )

        job["thread"] = thread
        thread.start()

        return job

    def pause(self, group="default"):

        job = self._get(group)

        if not job:
            return False

        job["pause"].clear()
        job["state"] = "paused"

        return True

    def resume(self, group="default"):

        job = self._get(group)

        if not job:
            return False

        job["pause"].set()
        job["state"] = "playing"

        return True

    def stop(self, group="default"):

        job = self._get(group)

        if not job:
            return False

        job["stop"].set()
        job["pause"].set()

        thread = job.get("thread")

        if thread and thread.is_alive():
            thread.join(timeout=3)

        return True

    def stop_all(self):

        with self.lock:
            groups = list(self.jobs.keys())

        for group in groups:
            self.stop(group)

    def set_volume(self, value, group="default"):

        job = self._get(group)

        if not job:
            return False

        job["volume"] = max(
            0.0, min(2.0, float(value))
        )

        return True

    def status(self, group="default"):

        job = self._get(group)

        if not job:
            return {
                "state": "idle",
                "error": None
            }

        return {
            "state": job["state"],
            "error": job["error"]
        }


class BOY:

    def __init__(self):

        self.decoder = Decoder()
        self.player = Player(self.decoder)

    def play(self, source, sink, group="default", **kwargs):

        return self.player.play(
            source,
            sink,
            group=group,
            **kwargs
        )

    def pause(self, group="default"):
        return self.player.pause(group)

    def resume(self, group="default"):
        return self.player.resume(group)

    def stop(self, group="default"):
        return self.player.stop(group)

    def stop_all(self):
        return self.player.stop_all()

    def set_volume(self, value, group="default"):
        return self.player.set_volume(value, group)

    def status(self, group="default"):
        return self.player.status(group)

    def duration(self, path):
        return self.decoder.duration(path)

    def close(self):
        self.stop_all()


__all__ = [
    "BOY",
    "Decoder",
    "Downloader",
    "Player",
    "Processor",
    "BOYError",
    "DownloadError",
    "DecodeError",
    "PlaybackError"
]
