import os
import random
import time
import board
import busio
import digitalio
import storage
import sdcardio
import audiobusio
import audiocore
import adafruit_tlv320

try:
    import audiomp3
except ImportError:
    audiomp3 = None
    print("MP3 support unavailable in this CircuitPython build")

MUSIC_FOLDER = "/sd/music"
SAMPLE_RATE = 44100
AUX_CONNECTED_LEVEL = False  # Change to True if GP14 is HIGH with plug fully in.
AUX_DEBOUNCE = 0.15
BUTTON_DEBOUNCE = 0.04
CLICK_WINDOW = 0.4

volume = -24
MIN_VOLUME = -30
MAX_VOLUME = -12
VOLUME_STEP = 2
SPEAKER_GAIN = 6
DAC_VOLUME = -12


def input_pin(pin):
    p = digitalio.DigitalInOut(pin)
    p.direction = digitalio.Direction.INPUT
    p.pull = digitalio.Pull.UP
    return p


class Button:
    def __init__(self, pin):
        self.pin = input_pin(pin)
        self.stable = self.pin.value
        self.candidate = self.stable
        self.changed_at = time.monotonic()

    def pressed(self, now):
        value = self.pin.value
        if value != self.candidate:
            self.candidate = value
            self.changed_at = now
        if value != self.stable and now - self.changed_at >= BUTTON_DEBOUNCE:
            self.stable = value
            return not value
        return False


up = Button(board.GP6)
down = Button(board.GP7)
play_button = Button(board.GP8)
skip = Button(board.GP9)
aux_pin = input_pin(board.GP14)

reset_pin = digitalio.DigitalInOut(board.GP13)
reset_pin.direction = digitalio.Direction.OUTPUT
reset_pin.value = False
time.sleep(0.1)
reset_pin.value = True
time.sleep(0.1)

i2c = busio.I2C(board.GP5, board.GP4)
dac = adafruit_tlv320.TLV320DAC3100(i2c)
dac.configure_clocks(sample_rate=SAMPLE_RATE, bit_depth=16)
dac.speaker_output = True
dac.dac_volume = DAC_VOLUME
dac.speaker_gain = SPEAKER_GAIN
dac.speaker_volume = volume
dac.speaker_mute = False
audio = audiobusio.I2SOut(
    bit_clock=board.GP10, word_select=board.GP11, data=board.GP12
)

tracks = []
try:
    spi = busio.SPI(clock=board.GP18, MOSI=board.GP19, MISO=board.GP16)
    sd = sdcardio.SDCard(spi, board.GP17)
    storage.mount(storage.VfsFat(sd), "/sd")
    tracks = sorted(
        name for name in os.listdir(MUSIC_FOLDER)
        if name.lower().endswith(".wav")
        or (audiomp3 is not None and name.lower().endswith(".mp3"))
    )
    print("Found", len(tracks), "playable file(s)")
except OSError as e:
    print("SD card / music folder unavailable:", e)

source = None
aux_state = aux_pin.value == AUX_CONNECTED_LEVEL
aux_candidate = aux_state
aux_changed_at = time.monotonic()
print("GP14 initial:", int(aux_pin.value), "AUX:", aux_state)

index = 0
shuffle = False
want_playing = False
muted = False
wave_file = None
sample = None
failed_tracks = 0
clicks = 0
last_click = 0


def stop_track():
    global wave_file, sample
    audio.stop()
    if sample is not None:
        sample.deinit()
        sample = None
    if wave_file is not None:
        wave_file.close()
        wave_file = None


def select_next():
    global index
    if shuffle and len(tracks) > 1:
        offset = random.randint(1, len(tracks) - 1)
        index = (index + offset) % len(tracks)
    else:
        index = (index + 1) % len(tracks)


def start_track():
    global wave_file, sample
    name = tracks[index]
    try:
        wave_file = open(MUSIC_FOLDER + "/" + name, "rb")
        if name.lower().endswith(".mp3"):
            sample = audiomp3.MP3Decoder(wave_file)
        else:
            sample = audiocore.WaveFile(wave_file)
        if (
            sample.sample_rate != SAMPLE_RATE
            or sample.bits_per_sample != 16
            or sample.channel_count != 2
        ):
            raise ValueError("Requires 44.1 kHz, 16-bit, stereo audio")
        audio.play(sample)
        print("Playing:", name)
        return True
    except (OSError, ValueError, RuntimeError, MemoryError) as e:
        print("Cannot play", name, ":", e)
        stop_track()
        return False


def set_source(new_source):
    global source, muted, clicks, failed_tracks
    stop_track()
    muted = False
    dac.speaker_mute = True
    dac.configure_analog_inputs(
        left_dac=adafruit_tlv320.DAC_ROUTE_MIXER,
        right_dac=adafruit_tlv320.DAC_ROUTE_MIXER,
        left_ain1=(new_source == "AUX"),
        left_ain2=False,
        right_ain2=(new_source == "AUX"),
    )
    dac.speaker_mute = False
    source = new_source
    clicks = 0
    failed_tracks = 0
    print("Source:", source)


print("Ready: GP8 plays/pauses SD or mutes AUX")
while True:
    now = time.monotonic()

    current_aux = aux_pin.value == AUX_CONNECTED_LEVEL
    if current_aux != aux_candidate:
        aux_candidate = current_aux
        aux_changed_at = now
    if current_aux != aux_state and now - aux_changed_at >= AUX_DEBOUNCE:
        aux_state = current_aux
        print("GP14:", int(aux_pin.value), "AUX:", aux_state)

    desired_source = "AUX" if aux_state else "SD"
    if desired_source != source:
        set_source(desired_source)

    if up.pressed(now):
        volume = min(volume + VOLUME_STEP, MAX_VOLUME)
        dac.speaker_volume = volume
        print("Speaker volume:", volume, "dB")

    if down.pressed(now):
        volume = max(volume - VOLUME_STEP, MIN_VOLUME)
        dac.speaker_volume = volume
        print("Speaker volume:", volume, "dB")

    if play_button.pressed(now):
        if source == "AUX":
            muted = not muted
            dac.speaker_mute = muted
            print("AUX muted:", muted)
        else:
            want_playing = not want_playing
            failed_tracks = 0
            if sample is not None:
                if want_playing:
                    audio.resume()
                else:
                    audio.pause()
            print("SD playing:", want_playing)

    if skip.pressed(now) and source == "SD":
        clicks += 1
        last_click = now
    if clicks and skip.stable and now - last_click >= CLICK_WINDOW:
        if clicks >= 3:
            shuffle = not shuffle
            print("Shuffle:", shuffle)
        elif tracks:
            stop_track()
            if clicks == 1:
                select_next()
            else:
                index = (index - 1) % len(tracks)
            failed_tracks = 0
        clicks = 0

    if source == "SD" and tracks and want_playing:
        if sample is not None and not audio.playing and not audio.paused:
            stop_track()
            select_next()
            failed_tracks = 0
        if sample is None:
            if start_track():
                failed_tracks = 0
            else:
                failed_tracks += 1
                if failed_tracks >= len(tracks):
                    want_playing = False
                    print("No compatible tracks. Convert files and restart.")
                else:
                    index = (index + 1) % len(tracks)

    time.sleep(0.01)
