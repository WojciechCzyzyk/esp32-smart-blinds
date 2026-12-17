// ============================================================================
// ESP32 SMART BLINDS SYSTEM — CENTRAL PRODUCTION CONTROLLER (C++20)
// ============================================================================

#include <Arduino.h>
#include <cctype>
#include <cstdlib>
#include <cstring>
#include "BlindsManager.h"
#include "BlindsSequencer.h"

// 1. Bezpieczna, tymczasowa mapa pinów dla klasycznego ESP32 (bez GPIO 28-31 i pinów bootowania)
// Para przekaźników dla każdej rolety: Pin Zasilania (Power) oraz Pin Kierunku (Direction)
namespace HardwareConfig {
    constexpr uint8_t CORNER_1_PWR = 16; constexpr uint8_t CORNER_1_DIR = 17;
    constexpr uint8_t CORNER_2_PWR = 18; constexpr uint8_t CORNER_2_DIR = 19;
    constexpr uint8_t TARAS_1_PWR  = 21; constexpr uint8_t TARAS_1_DIR  = 22;
    constexpr uint8_t TARAS_2_PWR  = 23; constexpr uint8_t TARAS_2_DIR  = 25;
    constexpr uint8_t KUCHNIA_PWR  = 26; constexpr uint8_t KUCHNIA_DIR  = 27;
}

// 2. Alokacja obiektów rolet z fabrycznymi (domyślnymi) czasami pełnego przejazdu
// Wartości te zostaną automatycznie nadpisane z pamięci Flash (NVS) po udanej kalibracji.
BlindsManager blindSalonCorner1(ID_BLIND_SALON_CORNER_1, HardwareConfig::CORNER_1_PWR, HardwareConfig::CORNER_1_DIR, 18000); // 18s
BlindsManager blindSalonCorner2(ID_BLIND_SALON_CORNER_2, HardwareConfig::CORNER_2_PWR, HardwareConfig::CORNER_2_DIR, 18000); // 18s
BlindsManager blindTaras1(ID_BLIND_TARAS_1, HardwareConfig::TARAS_1_PWR, HardwareConfig::TARAS_1_DIR, 22000);               // 22s
BlindsManager blindTaras2(ID_BLIND_TARAS_2, HardwareConfig::TARAS_2_PWR, HardwareConfig::TARAS_2_DIR, 22000);               // 22s
BlindsManager blindKuchnia(ID_BLIND_KUCHNIA, HardwareConfig::KUCHNIA_PWR, HardwareConfig::KUCHNIA_DIR, 15000);               // 15s

// 3. Centralna tablica wskaźników — interfejs dla orkiestratora sekwencyjnego
BlindsManager* globalBlinds[ID_NUM_BLINDS] = {
    &blindSalonCorner1,
    &blindSalonCorner2,
    &blindTaras1,
    &blindTaras2,
    &blindKuchnia
};

// 4. Instancja sekwencera prądowego zarządzającego budżetem USB
BlindsSequencer sequencer(globalBlinds, ID_NUM_BLINDS);

namespace {
    constexpr size_t CMD_BUFFER_SIZE = 48;
    char cmdBuffer[CMD_BUFFER_SIZE];
    size_t cmdLength = 0;

    const char* stateToText(BlindState state) {
        switch (state) {
            case BlindState::MOVING_UP:   return "UP";
            case BlindState::MOVING_DOWN: return "DOWN";
            case BlindState::STOPPED:
            default:                      return "STOPPED";
        }
    }

    bool parseBlindId(const char* arg, int& outId) {
        if (arg == nullptr || *arg == '\0') return false;
        char* endPtr = nullptr;
        long parsed = std::strtol(arg, &endPtr, 10);
        while (endPtr != nullptr && *endPtr == ' ') ++endPtr;
        if (endPtr == arg || (endPtr != nullptr && *endPtr != '\0')) return false;
        if (parsed < 0 || parsed >= ID_NUM_BLINDS) return false;
        outId = static_cast<int>(parsed);
        return true;
    }

    void printStatus() {
        for (int i = 0; i < ID_NUM_BLINDS; ++i) {
            const auto pct = globalBlinds[i]->getPercentage();
            Serial.printf("STAT id=%d state=%s pos=%d move_ms=%lu\n",
                          i,
                          stateToText(globalBlinds[i]->getState()),
                          pct.has_value() ? static_cast<int>(*pct) : -1,
                          static_cast<unsigned long>(globalBlinds[i]->getMoveTime()));
        }
        Serial.println("OK STATUS");
    }

    void executeSerialCommand(char* line) {
        while (*line == ' ' || *line == '\t') ++line;
        size_t len = std::strlen(line);
        while (len > 0 && (line[len - 1] == ' ' || line[len - 1] == '\t')) {
            line[--len] = '\0';
        }
        if (len == 0) return;

        for (size_t i = 0; i < len; ++i) {
            line[i] = static_cast<char>(std::toupper(static_cast<unsigned char>(line[i])));
        }

        char* space = std::strchr(line, ' ');
        const char* arg = nullptr;
        if (space != nullptr) {
            *space = '\0';
            arg = space + 1;
            while (*arg == ' ' || *arg == '\t') ++arg;
        }

        if (std::strcmp(line, "UP") == 0 || std::strcmp(line, "DOWN") == 0) {
            int id = -1;
            if (!parseBlindId(arg, id)) {
                Serial.printf("ERR BAD_ID expected 0..%d\n", ID_NUM_BLINDS - 1);
                return;
            }
            const bool up = (std::strcmp(line, "UP") == 0);
            sequencer.addToQueue(id, up);
            Serial.printf("OK %s %d\n", line, id);
            return;
        }

        if (std::strcmp(line, "STOP") == 0) {
            int id = -1;
            if (!parseBlindId(arg, id)) {
                Serial.printf("ERR BAD_ID expected 0..%d\n", ID_NUM_BLINDS - 1);
                return;
            }
            globalBlinds[id]->stop();
            Serial.printf("OK STOP %d\n", id);
            return;
        }

        if (std::strcmp(line, "OPEN_ALL") == 0) {
            sequencer.openAll();
            Serial.println("OK OPEN_ALL");
            return;
        }

        if (std::strcmp(line, "CLOSE_ALL") == 0) {
            sequencer.closeAll();
            Serial.println("OK CLOSE_ALL");
            return;
        }

        if (std::strcmp(line, "ZONE_UP") == 0) {
            sequencer.controlZoneSalonKuchnia(true);
            Serial.println("OK ZONE_UP");
            return;
        }

        if (std::strcmp(line, "ZONE_DOWN") == 0) {
            sequencer.controlZoneSalonKuchnia(false);
            Serial.println("OK ZONE_DOWN");
            return;
        }

        if (std::strcmp(line, "ESTOP") == 0) {
            sequencer.emergencyStopAll();
            Serial.println("OK ESTOP");
            return;
        }

        if (std::strcmp(line, "STATUS") == 0) {
            printStatus();
            return;
        }

        if (std::strcmp(line, "HELP") == 0) {
            Serial.println("OK CMDS: UP <id>, DOWN <id>, STOP <id>, OPEN_ALL, CLOSE_ALL, ZONE_UP, ZONE_DOWN, ESTOP, STATUS");
            return;
        }

        Serial.printf("ERR UNKNOWN_CMD %s\n", line);
    }

    void serviceSerialCommands() {
        while (Serial.available() > 0) {
            const char ch = static_cast<char>(Serial.read());
            if (ch == '\r') continue;

            if (ch == '\n') {
                cmdBuffer[cmdLength] = '\0';
                cmdLength = 0;
                executeSerialCommand(cmdBuffer);
                continue;
            }

            if (cmdLength < CMD_BUFFER_SIZE - 1) {
                cmdBuffer[cmdLength++] = ch;
            } else {
                // Ochrona przed przepełnieniem bufora przy śmieciach na linii UART
                cmdLength = 0;
                Serial.println("ERR LINE_TOO_LONG");
            }
        }
    }
}

void setup() {
    Serial.begin(115200);
    Serial.println("\n--- [System] Inicjalizacja Sterownika Rolet ESP32 (C++20) ---");

    // Sprzętowy start każdego managera (ustawienie pinMode, wymuszenie HIGH na przekaźnikach i odczyt NVS)
    for (int i = 0; i < ID_NUM_BLINDS; i++) {
        globalBlinds[i]->begin();
    }

    Serial.println("[System] Szafa bezpieczna. Budżet prądowy USB zabezpieczony.");
    Serial.println("[System] UART gotowy (115200 8N1). Wpisz HELP po listę komend.\n");
}

void loop() {
    // 1. Nieblokująca obsługa komend z portu szeregowego (pyserial / monitor UART)
    serviceSerialCommands();

    // 2. Ciągłe, nieblokujące odpytywanie maszyn stanów i kolejki prądowej 1s
    sequencer.processQueue();
}
