import time
from collections import deque
from dataclasses import dataclass
from enum import Enum

# ============================================================================
# 1. SYMULATOR SPRZĘTU I FIRMWARE ESP32 (Odwzorowanie C++20 esp32-smart-blinds)
# ============================================================================

class BlindState(Enum):
    STOPPED = 0
    MOVING_UP = 1
    MOVING_DOWN = 2


@dataclass
class BlindTask:
    blind_id: int
    direction_up: bool


class VirtualClock:
    """Symuluje sprzętowy licznik millis() ESP32 bez czekania w czasie rzeczywistym."""
    def __init__(self):
        self.now_ms = 0

    def advance(self, step_ms: int):
        self.now_ms += step_ms


class Esp32BlindSim:
    """Odwzorowanie klasy BlindsManager z BlindsManager.cpp"""
    def __init__(self, blind_id: int, name: str, pin_pwr: int, pin_dir: int, move_time_ms: int, clock: VirtualClock):
        self.id = blind_id
        self.name = name
        self.pin_pwr = pin_pwr
        self.pin_dir = pin_dir
        self.move_time_ms = move_time_ms
        self.clock = clock

        self.state = BlindState.STOPPED
        self.exact_position = 0.0
        self.current_position_pct = 0
        self.last_update_time = 0
        self.movement_start_time = 0

        # Fizyczny stan przekaźników (Active LOW: False = HIGH/rozłączony, True = LOW/załączony)
        self.relay_pwr_active = False
        self.relay_dir_up = False
        self.direction_switched_under_load = False  # Detektor błędu interlocka!

    def write_hardware_pins(self, power_active: bool, direction_up: bool):
        if power_active:
            # WŁĄCZANIE: Najpierw bezpieczny wybór kierunku, potem interlock 50 ms, na końcu zasilanie
            if self.relay_pwr_active and (self.relay_dir_up != direction_up):
                self.direction_switched_under_load = True
            self.relay_dir_up = direction_up
            self.clock.advance(50)
            self.relay_pwr_active = True
        else:
            # WYŁĄCZANIE (STOP): Najpierw natychmiastowe odcięcie zasilania cewki, potem bezpieczny reset kierunku!
            self.relay_pwr_active = False
            self.clock.advance(50)
            self.relay_dir_up = direction_up


    def is_moving(self) -> bool:
        return self.state != BlindState.STOPPED

    def move_up(self):
        if self.is_moving():
            self.stop()
        self.state = BlindState.MOVING_UP
        self.last_update_time = self.clock.now_ms
        self.movement_start_time = self.last_update_time
        self.write_hardware_pins(True, True)

    def move_down(self):
        if self.is_moving():
            self.stop()
        self.state = BlindState.MOVING_DOWN
        self.last_update_time = self.clock.now_ms
        self.movement_start_time = self.last_update_time
        self.write_hardware_pins(True, False)

    def stop_pulse(self):
        # Odcinamy tylko zasilanie cewki przekaźnika (0 mA z USB), ruch wirtualny trwa dalej
        self.relay_pwr_active = False

    def stop(self):
        if self.state == BlindState.STOPPED:
            return
        self.write_hardware_pins(False, False)
        self.update()
        self.state = BlindState.STOPPED

    def update(self):
        if self.state == BlindState.STOPPED:
            return
        now = self.clock.now_ms
        delta_time = now - self.last_update_time
        self.last_update_time = now

        if (now - self.movement_start_time) >= self.move_time_ms:
            self.exact_position = 100.0 if self.state == BlindState.MOVING_UP else 0.0
            self.state = BlindState.STOPPED
            self.write_hardware_pins(False, False)
            self.current_position_pct = int(self.exact_position)
            return

        delta_pct = (delta_time / float(self.move_time_ms)) * 100.0
        if self.state == BlindState.MOVING_UP:
            self.exact_position = min(100.0, self.exact_position + delta_pct)
        elif self.state == BlindState.MOVING_DOWN:
            self.exact_position = max(0.0, self.exact_position - delta_pct)

        self.current_position_pct = int(self.exact_position + 0.5)


class Esp32SequencerSim:
    """Odwzorowanie klasy BlindsSequencer z BlindsSequencer.cpp"""
    PULSE_DURATION_MS = 1000

    def __init__(self, clock: VirtualClock):
        self.clock = clock
        self.blinds = [
            Esp32BlindSim(0, "SALON_CORNER_1", 25, 26, 18000, clock),
            Esp32BlindSim(1, "SALON_CORNER_2", 27, 28, 18000, clock),
            Esp32BlindSim(2, "TARAS_1",        12, 13, 22000, clock),
            Esp32BlindSim(3, "TARAS_2",        14, 15, 22000, clock),
            Esp32BlindSim(4, "KUCHNIA",        32, 33, 15000, clock),
        ]
        self.task_queue: deque[BlindTask] = deque()
        self.active_pulse_blind_id = -1
        self.pulse_start_time = 0

    def add_to_queue(self, blind_id: int, direction_up: bool):
        if blind_id < 0 or blind_id >= len(self.blinds):
            return
        if self.blinds[blind_id].is_moving():
            self.blinds[blind_id].stop()
            return
        self.task_queue.append(BlindTask(blind_id, direction_up))

    def process_queue(self):
        for b in self.blinds:
            b.update()

        if self.active_pulse_blind_id != -1:
            if (self.clock.now_ms - self.pulse_start_time) >= self.PULSE_DURATION_MS:
                self.blinds[self.active_pulse_blind_id].stop_pulse()
                self.active_pulse_blind_id = -1
            return

        if self.task_queue:
            task = self.task_queue.popleft()
            self.active_pulse_blind_id = task.blind_id
            self.pulse_start_time = self.clock.now_ms
            if task.direction_up:
                self.blinds[task.blind_id].move_up()
            else:
                self.blinds[task.blind_id].move_down()

    def open_all(self):
        for i in range(len(self.blinds)):
            self.add_to_queue(i, True)

    def emergency_stop_all(self):
        self.task_queue.clear()
        self.active_pulse_blind_id = -1
        for b in self.blinds:
            b.stop()

    def get_active_relays_count(self) -> int:
        return sum(1 for b in self.blinds if b.relay_pwr_active)

    def get_usb_current_ma(self) -> int:
        # ESP32 idle = 80 mA + 70 mA za każdy załączony przekaźnik
        return 80 + self.get_active_relays_count() * 70


# ============================================================================
# 2. AUTOMATYCZNE TESTY HIL / REGRESYJNE W PYTHONIE (Mock FNIRSI + Asercje)
# ============================================================================

def run_hil_test_suite():
    print("=== URUCHAMIANIE TESTÓW HIL: esp32-smart-blinds ===\n")

    # TEST 1: Budżet prądowy USB przy komendzie grupowej openAll()
    clock = VirtualClock()
    seq = Esp32SequencerSim(clock)
    seq.open_all()

    max_relays_observed = 0
    max_current_ma = 0

    # Symulujemy 25 sekund pracy pętli loop() z krokiem 10 ms (jak próbkowanie 100 Hz)
    for _ in range(2500):
        seq.process_queue()
        max_relays_observed = max(max_relays_observed, seq.get_active_relays_count())
        max_current_ma = max(max_current_ma, seq.get_usb_current_ma())
        clock.advance(10)

    assert max_relays_observed == 1, f"BŁĄD BUDŻETU! Aktywne przekaźniki naraz: {max_relays_observed}"
    assert max_current_ma <= 150, f"BŁĄD PRĄDU USB! Szczyt: {max_current_ma} mA"
    for b in seq.blinds:
        assert b.current_position_pct == 100, f"Roleta {b.name} nie dojechała do 100% ({b.current_position_pct}%)"
    print(f"[PASS] TEST 1 (Budżet USB & Kaskada openAll): max przekaźników={max_relays_observed}, max prąd={max_current_ma} mA, wszystkie rolety=100%")

    # TEST 2: Dokładność matematyki delty (pozycja częściowa po 50% czasu przejazdu)
    clock2 = VirtualClock()
    seq2 = Esp32SequencerSim(clock2)
    seq2.add_to_queue(4, True)  # KUCHNIA (czas pełnego ruchu = 15000 ms)
    for _ in range(750):  # 750 * 10 ms = 7500 ms (dokładnie połowa z 15000 ms)
        seq2.process_queue()
        clock2.advance(10)

    kuchnia_pct = seq2.blinds[4].current_position_pct
    assert 49 <= kuchnia_pct <= 51, f"BŁĄD MATEMATYKI POZYCJI! Oczekiwano ~50%, jest {kuchnia_pct}%"
    print(f"[PASS] TEST 2 (Matematyka pozycji float): Kuchnia po 7.5s / 15s = {kuchnia_pct}%")

    # TEST 3: Detekcja przełączenia kierunku pod obciążeniem przy emergencyStopAll()
    clock3 = VirtualClock()
    seq3 = Esp32SequencerSim(clock3)
    seq3.add_to_queue(0, True)  # Start rolety 0 w GÓRĘ
    seq3.process_queue()        # Teraz trwa impuls 1s (relay_pwr_active == True, dir == UP)
    clock3.advance(200)
    seq3.emergency_stop_all()   # Awaryjne zatrzymanie w trakcie impulsu!

    switched_under_load = any(b.direction_switched_under_load for b in seq3.blinds)
    if switched_under_load:
        print("[WARN] TEST 3 (Bezpieczeństwo Interlocka przy STOP): Wykryto zmianę kierunku PIN_DIR przed odcięciem PIN_PWR podczas emergencyStopAll()!")
    else:
        print("[PASS] TEST 3 (Bezpieczeństwo Interlocka przy STOP): Brak przełączenia kierunku pod napięciem.")


if __name__ == "__main__":
    run_hil_test_suite()
