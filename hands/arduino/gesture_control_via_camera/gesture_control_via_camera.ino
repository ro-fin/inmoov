#include <Servo.h>

// RoboAttis gesture receiver firmware for Arduino Nano (ATmega328P) on a Nano expansion board.
// COM-port auto-search is handled by the Windows app on every launch.
// This board-side sketch only waits for the host to find the correct port,
// then responds to STATUS / PING / POSE / POSE2 commands once the serial link opens.
// This is the HANDS board of the InMoov robot: it answers BOARD with "BOARD HANDS" so the
// controller can tell it apart from the HEAD (Uno + PCA9685) and BODY (Nano) boards.
//
// Two robot hands, 12 servos driven straight from the Nano's digital pins:
//   robot right hand: thumb D2, index D3, middle D4, ring D5, pinky D6, wrist D7
//   robot left hand:  thumb D8, index D9, middle D10, ring D11, pinky D12, wrist D13
//   POSE  t i m r p w                    -> both hands take the same six values
//   POSE2 t i m r p w  t i m r p w       -> right hand first, then left hand
//
// Command values are closure: 0 = open hand, channel max = fully closed (thumb 0..60,
// fingers 0..160). Each maps linearly onto that servo's configured angle range, so an open
// palm puts every finger servo at its minimum angle and a fist at its maximum angle.
// Wrist 0..160 maps onto its own range; 80 is centre.
//
// Power the servos from the expansion board's external supply, not from USB:
// 12 servos draw far more current than the Nano's 5 V pin can give.

namespace {
constexpr unsigned long kBaudRate = 115200;
constexpr uint16_t kServoMinMicros = 900;
constexpr uint16_t kServoMaxMicros = 2100;
constexpr int kServoAngleMax = 180;   // servo angle range covered by kServoMin/MaxMicros
constexpr uint8_t kChannelCount = 6;
constexpr uint8_t kHandCount = 2;
constexpr uint8_t kSmoothingDivisor = 12;
constexpr uint8_t kMaxStepPerLoop = 1;
constexpr bool kPoseAckEnabled = false;
constexpr uint8_t kTargetDeadband = 8;
constexpr uint8_t kFingerCommandStep = 6;
constexpr uint8_t kThumbCommandStep = 2;
constexpr uint8_t kWristCommandStep = 6;
constexpr uint8_t kMinimumPulseDeltaMicros = 10;
constexpr unsigned long kServoUpdateIntervalMs = 20;

const char* kChannelNames[kChannelCount] = {"thumb", "index", "middle", "ring", "pinky", "wrist"};
const char* kHandNames[kHandCount] = {"right", "left"};
// Full command range per channel; must match the host app (thumb 60, others 160).
const int kChannelCommandMax[kChannelCount] = {60, 160, 160, 160, 160, 160};
// Command 0 -> safe minimum angle, command max -> safe maximum angle. Set a channel to true
// only if that servo is mounted the other way round.
const bool kServoInverted[kChannelCount] = {false, false, false, false, false, false};
const int kServoSafeMinimums[kChannelCount] = {20, 10, 10, 10, 10, 60};
const int kServoSafeMaximums[kChannelCount] = {110, 95, 95, 95, 95, 150};
// HOME / power-up: hand open, wrist centred.
const int kNeutralCommandValues[kChannelCount] = {0, 0, 0, 0, 0, 80};
// kServoPins[hand][channel]: hand 0 = robot right, hand 1 = robot left.
const uint8_t kServoPins[kHandCount][kChannelCount] = {
  {2, 3, 4, 5, 6, 7},
  {8, 9, 10, 11, 12, 13},
};

Servo servos[kHandCount][kChannelCount];
int currentValues[kHandCount][kChannelCount] = {{0, 0, 0, 0, 0, 80}, {0, 0, 0, 0, 0, 80}};
int targetValues[kHandCount][kChannelCount] = {{0, 0, 0, 0, 0, 80}, {0, 0, 0, 0, 0, 80}};
uint16_t lastPulses[kHandCount][kChannelCount] = {{0, 0, 0, 0, 0, 0}, {0, 0, 0, 0, 0, 0}};
String inputBuffer;
unsigned long lastServoUpdateMs = 0;
}

uint16_t valueToPulseWidth(int angle) {
  angle = constrain(angle, 0, kServoAngleMax);
  return map(angle, 0, kServoAngleMax, kServoMinMicros, kServoMaxMicros);
}

int maxCommandForChannel(uint8_t channelIndex) {
  return kChannelCommandMax[channelIndex];
}

int commandStepForChannel(uint8_t channelIndex) {
  if (channelIndex == 0) {
    return kThumbCommandStep;
  }
  if (channelIndex == 5) {
    return kWristCommandStep;
  }
  return kFingerCommandStep;
}

int normalizeCommandValue(uint8_t channelIndex, int commandValue) {
  const int maxValue = maxCommandForChannel(channelIndex);
  const int step = commandStepForChannel(channelIndex);
  commandValue = constrain(commandValue, 0, maxValue);
  if (step <= 1) {
    return commandValue;
  }
  const int snappedValue = ((commandValue + (step / 2)) / step) * step;
  return constrain(snappedValue, 0, maxValue);
}

int commandToServoValue(uint8_t channelIndex, int commandValue) {
  if (channelIndex >= kChannelCount) {
    return 0;
  }
  commandValue = normalizeCommandValue(channelIndex, commandValue);
  return map(
    commandValue,
    0,
    maxCommandForChannel(channelIndex),
    kServoSafeMinimums[channelIndex],
    kServoSafeMaximums[channelIndex]
  );
}

uint16_t commandToPulse(uint8_t channelIndex, int commandValue) {
  int fingerValue = commandToServoValue(channelIndex, commandValue);
  if (kServoInverted[channelIndex]) {
    fingerValue = kServoSafeMinimums[channelIndex] + kServoSafeMaximums[channelIndex] - fingerValue;
  }
  return valueToPulseWidth(fingerValue);
}

void writeServoValue(uint8_t handIndex, uint8_t channelIndex, int commandValue) {
  if (handIndex >= kHandCount || channelIndex >= kChannelCount) {
    return;
  }
  const uint16_t pulseWidthMicros = commandToPulse(channelIndex, commandValue);
  const uint16_t last = lastPulses[handIndex][channelIndex];
  if (last != 0 && abs(static_cast<int>(pulseWidthMicros) - static_cast<int>(last)) < kMinimumPulseDeltaMicros) {
    return;
  }
  servos[handIndex][channelIndex].writeMicroseconds(pulseWidthMicros);
  lastPulses[handIndex][channelIndex] = pulseWidthMicros;
}

void applyCurrentPose() {
  for (uint8_t handIndex = 0; handIndex < kHandCount; ++handIndex) {
    for (uint8_t channelIndex = 0; channelIndex < kChannelCount; ++channelIndex) {
      writeServoValue(handIndex, channelIndex, currentValues[handIndex][channelIndex]);
    }
  }
}

void setNeutralPose() {
  for (uint8_t handIndex = 0; handIndex < kHandCount; ++handIndex) {
    for (uint8_t channelIndex = 0; channelIndex < kChannelCount; ++channelIndex) {
      currentValues[handIndex][channelIndex] = kNeutralCommandValues[channelIndex];
      targetValues[handIndex][channelIndex] = kNeutralCommandValues[channelIndex];
    }
  }
  applyCurrentPose();
  lastServoUpdateMs = millis();
}

void attachServos() {
  // Set each servo's neutral pulse before attaching, so the first pulse it ever receives is the
  // home pose rather than the library's 1500 us default (no jump at power-up).
  for (uint8_t handIndex = 0; handIndex < kHandCount; ++handIndex) {
    for (uint8_t channelIndex = 0; channelIndex < kChannelCount; ++channelIndex) {
      const uint16_t pulse = commandToPulse(channelIndex, kNeutralCommandValues[channelIndex]);
      servos[handIndex][channelIndex].writeMicroseconds(pulse);
      servos[handIndex][channelIndex].attach(kServoPins[handIndex][channelIndex], kServoMinMicros, kServoMaxMicros);
      servos[handIndex][channelIndex].writeMicroseconds(pulse);
      lastPulses[handIndex][channelIndex] = pulse;
    }
  }
}

void printHelp() {
  Serial.println(F("GESTURE_CONTROL_VIA_CAMERA_READY"));
  Serial.println(F("BOARD HANDS"));
  Serial.println(F("HARDWARE: Arduino Nano, 12 servos on D2..D13"));
  Serial.println(F("FORMAT: POSE thumb index middle ring pinky wrist (both hands)"));
  Serial.println(F("FORMAT2: POSE2 <right: thumb index middle ring pinky wrist> <left: thumb index middle ring pinky wrist>"));
  Serial.println(F("HOME: open hand, wrist centred (thumb..pinky=0 wrist=80)"));
  Serial.println(F("RANGE: thumb=0..60 index=0..160 middle=0..160 ring=0..160 pinky=0..160 wrist=0..160"));
  Serial.println(F("MEANING: 0 = open (min angle), max = closed (max angle)"));
  Serial.println(F("PINS: right hand=D2..D7 left hand=D8..D13 (thumb index middle ring pinky wrist)"));
  Serial.println(F("INVERTED: thumb=0 index=0 middle=0 ring=0 pinky=0 wrist=0"));
  Serial.println(F("SAFE_LIMITS: thumb=20..110 index=10..95 middle=10..95 ring=10..95 pinky=10..95 wrist=60..150"));
  Serial.println(F("PULSE_US: 900..2100"));
}

void setHandTargets(uint8_t handIndex, const int* values) {
  for (uint8_t channelIndex = 0; channelIndex < kChannelCount; ++channelIndex) {
    const int constrainedValue = normalizeCommandValue(channelIndex, values[channelIndex]);
    if (abs(constrainedValue - targetValues[handIndex][channelIndex]) < kTargetDeadband) {
      continue;
    }
    targetValues[handIndex][channelIndex] = constrainedValue;
  }
}

void printPoseAck() {
  Serial.print(F("ACK POSE"));
  for (uint8_t handIndex = 0; handIndex < kHandCount; ++handIndex) {
    Serial.print(' ');
    Serial.print(kHandNames[handIndex]);
    Serial.print(':');
    for (uint8_t channelIndex = 0; channelIndex < kChannelCount; ++channelIndex) {
      Serial.print(' ');
      Serial.print(kChannelNames[channelIndex]);
      Serial.print('=');
      Serial.print(targetValues[handIndex][channelIndex]);
    }
  }
  Serial.println();
}

void handlePoseCommand(const String& line) {
  int values[kChannelCount] = {0, 0, 0, 0, 0, 0};
  int parsed = sscanf(line.c_str(), "POSE %d %d %d %d %d %d",
                      &values[0], &values[1], &values[2], &values[3], &values[4], &values[5]);
  if (parsed != kChannelCount) {
    Serial.println(F("ERR BAD_POSE"));
    return;
  }
  for (uint8_t handIndex = 0; handIndex < kHandCount; ++handIndex) {
    setHandTargets(handIndex, values);
  }
  if (kPoseAckEnabled) {
    printPoseAck();
  }
}

void handlePose2Command(const String& line) {
  int values[kHandCount][kChannelCount] = {{0, 0, 0, 0, 0, 0}, {0, 0, 0, 0, 0, 0}};
  int parsed = sscanf(line.c_str(), "POSE2 %d %d %d %d %d %d %d %d %d %d %d %d",
                      &values[0][0], &values[0][1], &values[0][2], &values[0][3], &values[0][4], &values[0][5],
                      &values[1][0], &values[1][1], &values[1][2], &values[1][3], &values[1][4], &values[1][5]);
  if (parsed != kChannelCount * kHandCount) {
    Serial.println(F("ERR BAD_POSE2"));
    return;
  }
  for (uint8_t handIndex = 0; handIndex < kHandCount; ++handIndex) {
    setHandTargets(handIndex, values[handIndex]);
  }
  if (kPoseAckEnabled) {
    printPoseAck();
  }
}

void handleLine(const String& line) {
  if (line.length() == 0) {
    return;
  }
  if (line == "PING") {
    Serial.println(F("PONG"));
    return;
  }
  if (line == "STATUS") {
    Serial.println(F("STATUS READY BOARD=HANDS"));
    return;
  }
  if (line == "BOARD") {
    Serial.println(F("BOARD HANDS"));
    return;
  }
  if (line == "HELP") {
    printHelp();
    return;
  }
  if (line == "HOME") {
    setNeutralPose();
    Serial.println(F("HOME READY"));
    return;
  }
  if (line.startsWith("POSE2 ")) {
    handlePose2Command(line);
    return;
  }
  if (line.startsWith("POSE ")) {
    handlePoseCommand(line);
    return;
  }
  Serial.print(F("ERR UNKNOWN_COMMAND "));
  Serial.println(line);
}

void updateSmoothedPose() {
  const unsigned long now = millis();
  if (now - lastServoUpdateMs < kServoUpdateIntervalMs) {
    return;
  }

  bool changed = false;
  for (uint8_t handIndex = 0; handIndex < kHandCount; ++handIndex) {
    for (uint8_t channelIndex = 0; channelIndex < kChannelCount; ++channelIndex) {
      const int current = currentValues[handIndex][channelIndex];
      const int target = targetValues[handIndex][channelIndex];
      if (current == target) {
        continue;
      }
      const int delta = target - current;
      int step = delta / kSmoothingDivisor;
      if (step == 0) {
        step = delta > 0 ? 1 : -1;
      }
      step = constrain(step, -static_cast<int>(kMaxStepPerLoop), static_cast<int>(kMaxStepPerLoop));
      currentValues[handIndex][channelIndex] = constrain(current + step, 0, maxCommandForChannel(channelIndex));
      changed = true;
    }
  }
  if (changed) {
    applyCurrentPose();
    lastServoUpdateMs = now;
  }
}

void setup() {
  inputBuffer.reserve(80);
  attachServos();
  setNeutralPose();

  Serial.begin(kBaudRate);
  while (!Serial) {
    ;
  }

  printHelp();
}

void loop() {
  while (Serial.available() > 0) {
    const char incoming = static_cast<char>(Serial.read());
    if (incoming == '\r') {
      continue;
    }
    if (incoming == '\n') {
      handleLine(inputBuffer);
      inputBuffer = "";
      continue;
    }
    if (inputBuffer.length() < 80) {
      inputBuffer += incoming;
    }
  }

  updateSmoothedPose();
}
