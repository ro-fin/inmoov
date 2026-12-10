#include <Servo.h>
#include <Wire.h>
#include <stdlib.h>
#include <string.h>
#include <avr/wdt.h>

uint8_t resetCause __attribute__((section(".noinit")));
void captureResetCause(void) __attribute__((naked, section(".init3")));
void captureResetCause(void) {
  resetCause = MCUSR;
  MCUSR = 0;
  wdt_disable();
}

uint16_t crc16(const char *text) {
  uint16_t crc = 0xffff;
  while (*text) {
    crc ^= (uint16_t)(uint8_t)*text++ << 8;
    for (uint8_t i=0; i<8; ++i) crc = (crc & 0x8000) ? (crc << 1)^0x1021 : crc << 1;
  }
  return crc;
}
bool framedReply = false, cacheReply = false, cacheValid = false;
uint16_t replySequence = 0, lastSequence = 0, lastRequestCrc = 0, requestCrc = 0;
char cachedReply[100] = {};
void sendFrame(uint16_t sequence, const char *payload) {
  char body[112];
  snprintf(body, sizeof(body), "%u,%s", sequence, payload);
  char checksum[6];
  snprintf(checksum, sizeof(checksum), "%04X", crc16(body));
  Serial.print('@'); Serial.print(body); Serial.print('*'); Serial.println(checksum);
}
class Reply : public Print {
  char line[100];
  uint8_t size = 0;
public:
  using Print::write;
  size_t write(uint8_t c) override {
    if (!framedReply) return Serial.write(c);
    if (c == '\r') return 1;
    if (c == '\n') {
      line[size] = 0;
      sendFrame(replySequence, line);
      if (cacheReply) {
        strcpy(cachedReply, line);
        lastSequence = replySequence; lastRequestCrc = requestCrc; cacheValid = true;
      }
      size = 0;
    } else if (size < sizeof(line)-1) line[size++] = c;
    return 1;
  }
} reply;

// ATmega2560, one board for body and both hands. Outputs stay off at boot.
// Body command slots retain the Studio D2..D13 protocol; PINS are physical Mega pins.
// Slot order: left omo/rotate/shoulder/bicep, right same, hip/waist/neck/chin.
constexpr uint8_t COUNT = 12;
constexpr uint8_t PINS[COUNT] = {40, 36, 38, 34, 32, 28, 30, 26, 22, 24, 44, 42};
int8_t pinIndex(long pin) {
  for (uint8_t i=0; i<COUNT; ++i) if (i + 2 == pin) return i;
  return -1;
}
constexpr unsigned long BAUD = 115200, TIMEOUT_MS = 2000;
constexpr unsigned long FRAME_TIMEOUT_MS = 250;
constexpr uint8_t SERIAL_BYTE_BUDGET = 64;
constexpr uint16_t MIN_PULSE_US = 500, MAX_PULSE_US = 2500;
// 270-degree positional servos use calibrated microseconds, never Servo.write(angle).
// Arm profiles: 0 / 135 / 270 degrees -> 500 / 1500 / 2500 us. Torso and neck profiles use
// MyRobotLab's 180-degree servo mapping (0 / 180 degrees -> 544 / 2400 us).
// The controller supplies these endpoints with every ANGLE command.
Servo servos[COUNT];
char buffer[144];
uint8_t length = 0;
bool overflow = false;
bool discardPartial = false;
unsigned long lastByteAt = 0;
unsigned long lastContact = 0;
bool watchdogArmed = true;
uint16_t commandedUs[COUNT] = {};
uint16_t bodyMin[COUNT] = {}, bodyMax[COUNT] = {}, bodyHome[COUNT] = {};
bool bodyConfigured[COUNT] = {};
void contact() { lastContact = millis(); watchdogArmed = true; }


// Physical hand pins: right (23..33 odd), then left (35..45 odd).
constexpr uint8_t HAND_PINS[12] = {23,25,27,29,31,33,35,37,39,41,43,45};
constexpr int HAND_MAX[6] = {60,160,160,160,160,160};
constexpr int HAND_LOW[6] = {20,10,10,10,10,60};
constexpr int HAND_HIGH[6] = {110,95,95,95,95,150};
Servo handServos[12];
uint8_t handMin[12] = {}, handMax[12] = {}, handHome[12] = {};
uint8_t handCurrent[12] = {}, handTarget[12] = {};
bool handConfigured[12] = {};
unsigned long handLastStep = 0;
void writeHand(uint8_t i, int value) {
  const uint8_t channel = i % 6;
  const int angle = map(value, 0, HAND_MAX[channel], HAND_LOW[channel], HAND_HIGH[channel]);
  handServos[i].writeMicroseconds(map(angle, 0, 180, 900, 2100));
}
void handsOff() {
  for (uint8_t i=0; i<12; ++i) {
    handServos[i].detach();
    pinMode(HAND_PINS[i], OUTPUT);
    digitalWrite(HAND_PINS[i], LOW);
  }
}
void setHand(uint8_t i, int value) {
  handTarget[i] = constrain(value, handMin[i], handMax[i]);
  if (!handServos[i].attached()) {
    handCurrent[i] = handHome[i];
    writeHand(i, handCurrent[i]);
    handServos[i].attach(HAND_PINS[i], 900, 2100);
    writeHand(i, handCurrent[i]);
  }
}
void handsHome() {
  for (uint8_t i=0; i<12; ++i) setHand(i, handHome[i]);
}
void handTick() {
  if (millis() - handLastStep < 50) return;
  handLastStep = millis();
  for (uint8_t i=0; i<12; ++i) if (handServos[i].attached() && handCurrent[i] != handTarget[i]) {
    handCurrent[i] += constrain((int)handTarget[i] - handCurrent[i], -5, 5);
    writeHand(i, handCurrent[i]);
  }
}
void handOff(uint8_t i) {
  handServos[i].detach();
  pinMode(HAND_PINS[i], OUTPUT);
  digitalWrite(HAND_PINS[i], LOW);
}
void handsPose(char *values) {
  int parsed[12];
  for (uint8_t i=0; i<12; ++i) {
    char *end;
    if (!values || !*values) { reply.println(F("ERR,HANDS_VALUES")); return; }
    long value = strtol(values, &end, 10);
    if (end == values || !handConfigured[i] || value < handMin[i] || value > handMax[i] ||
        (i < 11 ? *end != ',' : *end != 0)) {
      reply.println(F("ERR,HANDS_VALUES")); return;
    }
    parsed[i] = value;
    values = i < 11 ? end + 1 : end;
  }
  for (uint8_t i=0; i<12; ++i) setHand(i, parsed[i]);
  contact();
  reply.println(F("HANDS_OK"));
}


// Existing face PCA9685 wiring: one 0x40 board on Mega SDA20/SCL21.
// These are logical head channels; the prior Uno firmware swapped PCA 10..13.
constexpr uint8_t FACE_ADDR = 0x40;
constexpr uint8_t FACE_COUNT = 16;
const uint8_t FACE_PHYSICAL[FACE_COUNT] = {0,1,2,3,4,5,6,7,8,9,12,13,10,11,14,15};
const uint16_t FACE_MIN[FACE_COUNT] = {1072,1375,1257,1187,1367,1453,1420,1287,1362,1322,1366,1300,1396,1330,1300,1300};
const uint16_t FACE_MAX[FACE_COUNT] = {1877,1715,1742,1742,1527,1623,1520,1592,1677,1670,1500,1700,1551,1490,1700,1700};
uint16_t faceMin[FACE_COUNT] = {}, faceMax[FACE_COUNT] = {}, faceHome[FACE_COUNT] = {};
bool faceConfigured[FACE_COUNT] = {};
uint16_t faceCurrent[FACE_COUNT] = {};
uint16_t faceTarget[FACE_COUNT] = {};
bool faceOn[FACE_COUNT] = {};
bool faceReady = false;
unsigned long faceLastStep = 0;
bool faceWriteReg(uint8_t reg, uint8_t value) {
  Wire.beginTransmission(FACE_ADDR); Wire.write(reg); Wire.write(value);
  return Wire.endTransmission() == 0;
}
bool facePwm(uint8_t ch, uint16_t pulse) {
  uint16_t ticks = pulse == 0 ? 4096 : ((uint32_t)pulse * 4096 + 10000) / 20000;
  Wire.beginTransmission(FACE_ADDR); Wire.write(0x06 + 4 * ch);
  Wire.write(0); Wire.write(0); Wire.write(ticks & 255); Wire.write(ticks >> 8);
  return Wire.endTransmission() == 0;
}
void faceOff() {
  if (faceReady) for (uint8_t i=0; i<FACE_COUNT; ++i) facePwm(i, 0);
  for (uint8_t i=0; i<FACE_COUNT; ++i) faceOn[i] = false;
}
bool faceInit() {
  Wire.beginTransmission(FACE_ADDR);
  if (Wire.endTransmission() != 0) { faceReady = false; return false; }
  faceReady = faceWriteReg(0x00, 0x10) && faceWriteReg(0xFE, 121) && faceWriteReg(0x00, 0x20);
  if (!faceReady) return false;
  delay(5);
  faceReady = faceWriteReg(0x00, 0xA0);
  if (faceReady) faceOff();
  return faceReady;
}
void facePose(char *values) {
  if (!faceReady && !faceInit()) { reply.println(F("ERR,FACE_MISSING")); return; }
  int parsed[FACE_COUNT];
  for (uint8_t i=0; i<FACE_COUNT; ++i) {
    char *end;
    if (!values || !*values) { reply.println(F("ERR,FACE_VALUES")); return; }
    long value = strtol(values, &end, 10);
    if (end == values || (value != -1 && (!faceConfigured[i] || value < faceMin[i] || value > faceMax[i])) ||
        (i < FACE_COUNT-1 ? *end != ',' : *end != 0)) { reply.println(F("ERR,FACE_VALUES")); return; }
    parsed[i] = value;
    values = i < FACE_COUNT-1 ? end + 1 : end;
  }
  for (uint8_t i=0; i<FACE_COUNT; ++i) if (parsed[i] >= 0) {
    if (!faceOn[i]) {
      faceCurrent[i] = faceHome[i];
      if (!facePwm(FACE_PHYSICAL[i], faceCurrent[i])) { faceReady=false; reply.println(F("ERR,FACE_I2C")); return; }
      faceOn[i] = true;
    }
    faceTarget[i] = parsed[i];
  }
  contact();
  reply.println(F("FACE_OK"));
}
void faceTick() {
  if (!faceReady || millis() - faceLastStep < 50) return;
  faceLastStep = millis();
  for (uint8_t i=0; i<FACE_COUNT; ++i) if (faceOn[i] && faceCurrent[i] != faceTarget[i]) {
    int step = i == 11 ? 120 : (i >= 4 && i <= 7 ? 160 : 40);
    int delta = (int)faceTarget[i] - (int)faceCurrent[i];
    faceCurrent[i] += constrain(delta, -step, step);
    if (!facePwm(FACE_PHYSICAL[i], faceCurrent[i])) { faceReady=false; faceOff(); return; }
  }
}

void off(uint8_t pin) {
  int8_t index = pinIndex(pin);
  if (index < 0) return;
  servos[index].detach();
  pinMode(PINS[index], OUTPUT);
  digitalWrite(PINS[index], LOW);
  commandedUs[index] = 0;
}
void allOff() { for (uint8_t i=0; i<COUNT; ++i) off(i + 2); handsOff(); faceOff(); }
void invalidateProfiles() {
  for (uint8_t i=0; i<COUNT; ++i) bodyConfigured[i] = false;
  for (uint8_t i=0; i<12; ++i) handConfigured[i] = false;
  for (uint8_t i=0; i<FACE_COUNT; ++i) faceConfigured[i] = false;
}
void identity() { reply.println(F("PONG,ROBOATTIS,MEGA2560,ALL,24,115200,D22-D45,V4")); }
void reportSafety() {
  uint8_t body = 0, hands = 0, face = 0, profiles = 0;
  for (uint8_t i=0; i<COUNT; ++i) { body += servos[i].attached(); profiles += bodyConfigured[i]; }
  for (uint8_t i=0; i<12; ++i) { hands += handServos[i].attached(); profiles += handConfigured[i]; }
  for (uint8_t i=0; i<FACE_COUNT; ++i) { face += faceOn[i]; profiles += faceConfigured[i]; }
  reply.print(F("SAFETY,")); reply.print(body); reply.print(','); reply.print(hands);
  reply.print(','); reply.print(face); reply.print(','); reply.print(profiles);
  reply.print(','); reply.print(resetCause); reply.print(','); reply.println(WDTCSR);
}
void reportState() {
  for (uint8_t i=0; i<COUNT; ++i) {
    reply.print(F("STATE,")); reply.print(i + 2); reply.print(',');
    reply.println(commandedUs[i]);
  }
}
bool number(char *s, long &value) {
  if (!s || !*s) return false;
  char *p = s;
  if (*p == '-') ++p;
  if (!*p || strlen(p) > 6) return false;
  for (; *p; ++p) if (*p < '0' || *p > '9') return false;
  char *end;
  value = strtol(s, &end, 10);
  return !*end;
}
void process(char *line) {
  // Queries never enable outputs. No blocking reads or delay() in the loop.
  if (!*line || *line == ',' || strstr(line, ",,") || line[strlen(line)-1] == ',') {
    reply.println(F("ERR,EMPTY_FIELD")); return;
  }
  if (!strcmp(line, "PING")) { identity(); return; }
  if (!strcmp(line, "VERSION")) { reply.println(F("VERSION,ALL,V4,BODY,HANDS,FACE,CHANNELS,CRC16,PROFILES,HARDENED_20261119")); return; }
  if (!strcmp(line, "SAFETY")) { reportSafety(); return; }
  if (!strcmp(line, "STATUS")) { reportState(); return; }
  if (!strcmp(line, "BOARD")) { reply.println(F("BOARD MEGA2560 BODY HANDS FACE")); return; }
  if (!strncmp(line, "PROFILE_", 8)) {
    char *kind = strtok(line, ","), *indexText = strtok(NULL, ",");
    char *minText = strtok(NULL, ","), *maxText = strtok(NULL, ",");
    char *homeText = strtok(NULL, ","), *extra = strtok(NULL, ",");
    long index, low, high, home;
    if (!kind || !number(indexText,index) || !number(minText,low) ||
        !number(maxText,high) || !number(homeText,home) || extra ||
        low >= high || home < low || home > high) {
      reply.println(F("ERR,PROFILE_VALUES")); return;
    }
    if (!strcmp(kind, "PROFILE_BODY") && pinIndex(index) >= 0 &&
        low >= MIN_PULSE_US && high <= MAX_PULSE_US &&
        !servos[pinIndex(index)].attached()) {
      uint8_t i = pinIndex(index);
      bodyMin[i] = low; bodyMax[i] = high; bodyHome[i] = home; bodyConfigured[i] = true;
    } else if (!strcmp(kind, "PROFILE_HAND") && index >= 0 && index < 12 &&
               low >= 0 && high <= HAND_MAX[index % 6] && !handServos[index].attached()) {
      handMin[index] = low; handMax[index] = high; handHome[index] = home; handConfigured[index] = true;
    } else if (!strcmp(kind, "PROFILE_FACE") && index >= 0 && index < FACE_COUNT &&
               low >= FACE_MIN[index] && high <= FACE_MAX[index] && !faceOn[index]) {
      faceMin[index] = low; faceMax[index] = high; faceHome[index] = home; faceConfigured[index] = true;
    } else { reply.println(F("ERR,PROFILE_OR_ACTIVE")); return; }
    contact();
    reply.print(F("PROFILE_OK,")); reply.print(kind + 8); reply.print(','); reply.println(index);
    return;
  }
  if (!strcmp(line, "FACE_STATUS")) { reply.println(faceReady || faceInit() ? F("FACE_STATUS,1") : F("FACE_STATUS,0")); return; }
  if (!strcmp(line, "FACE_MOTION")) {
    bool settled = faceReady;
    for (uint8_t i=0; i<FACE_COUNT; ++i) if (faceOn[i] && faceCurrent[i] != faceTarget[i]) settled = false;
    reply.println(settled ? F("FACE_MOTION,1") : F("FACE_MOTION,0")); return;
  }
  if (!strcmp(line, "FACE_OFF")) { faceOff(); contact(); reply.println(F("FACE_OFF")); return; }
  if (!strncmp(line, "FACE_OFF,", 9)) {
    long index;
    if (!number(line + 9, index) || index < 0 || index >= FACE_COUNT) { reply.println(F("ERR,FACE_CHANNEL")); return; }
    if (faceReady) facePwm(FACE_PHYSICAL[index], 0);
    faceOn[index] = false;
    contact(); reply.print(F("FACE_OFF,")); reply.println(index); return;
  }
  if (!strncmp(line, "FACE_POSE,", 10)) { facePose(line + 10); return; }
  if (!strcmp(line, "HANDS_OFF")) { contact(); handsOff(); reply.println(F("HANDS_OFF")); return; }
  if (!strncmp(line, "HAND_OFF,", 9)) {
    long index;
    if (!number(line + 9, index) || index < 0 || index >= 12) { reply.println(F("ERR,HAND_CHANNEL")); return; }
    handOff(index); contact(); reply.print(F("HAND_OFF,")); reply.println(index); return;
  }
  if (!strncmp(line, "HAND_SET,", 9)) {
    char *comma = strchr(line + 9, ',');
    if (!comma) { reply.println(F("ERR,HAND_VALUES")); return; }
    *comma = 0;
    long index, value;
    if (!number(line + 9, index) || !number(comma + 1, value) || index < 0 || index >= 12 ||
        !handConfigured[index] || value < handMin[index] || value > handMax[index]) { reply.println(F("ERR,HAND_VALUES")); return; }
    setHand(index, value); contact();
    reply.print(F("HAND_OK,")); reply.print(index); reply.print(','); reply.println(value); return;
  }
  if (!strcmp(line, "HANDS_HOME")) {
    for (uint8_t i=0; i<12; ++i) if (!handConfigured[i]) { reply.println(F("ERR,HAND_PROFILE")); return; }
    contact(); handsHome(); reply.println(F("HANDS_HOME")); return;
  }
  if (!strcmp(line, "HAND_MOTION")) {
    bool settled = true;
    for (uint8_t i=0; i<12; ++i) if (handServos[i].attached() && handCurrent[i] != handTarget[i]) settled = false;
    reply.println(settled ? F("HAND_MOTION,1") : F("HAND_MOTION,0")); return;
  }
  if (!strncmp(line, "HANDS,", 6)) { handsPose(line + 6); return; }
  if (!strcmp(line, "HEARTBEAT")) { contact(); reply.println(F("ALIVE")); return; }
  if (!strcmp(line, "ALL_OFF")) { contact(); allOff(); reply.println(F("ALL_OFF")); return; }
  if (strstr(line, ",,") || !*line || line[strlen(line)-1] == ',') {
    reply.println(F("ERR,EMPTY_FIELD")); return;
  }
  char *command = strtok(line, ",");
  char *pinText = strtok(NULL, ",");
  char *pulseText = strtok(NULL, ",");
  char *extra = strtok(NULL, ",");
  long pin, pulse;
  if (!command || !number(pinText, pin) || pinIndex(pin) < 0) {
    reply.println(F("ERR,COMMAND_OR_PIN")); return;
  }
  if (!strcmp(command, "OFF") && !pulseText && !extra) {
    contact(); off(pin); reply.print(F("OFF,")); reply.println(pin); return;
  }
  bool checkOnly = !strcmp(command, "CHECK_ANGLE");
  if (!strcmp(command, "ANGLE") || checkOnly) {
    // ANGLE,pin,millidegrees,angleAtMinUs,angleAtMaxUs,minUs,maxUs
    long angle, lowAngle, highAngle, lowUs, highUs;
    char *highAngleText = strtok(NULL, ",");
    char *lowUsText = strtok(NULL, ",");
    char *highUsText = strtok(NULL, ",");
    char *trailing = strtok(NULL, ",");
    if (!number(pulseText, angle) || !number(extra, lowAngle) ||
        !number(highAngleText, highAngle) || !number(lowUsText, lowUs) ||
        !number(highUsText, highUs) || trailing || lowAngle == highAngle ||
        lowAngle < -360000 || lowAngle > 360000 || highAngle < -360000 || highAngle > 360000 ||
        angle < min(lowAngle, highAngle) || angle > max(lowAngle, highAngle) ||
        lowUs < MIN_PULSE_US || highUs > MAX_PULSE_US || lowUs >= highUs) {
      reply.println(F("ERR,ANGLE_OR_CALIBRATION")); return;
    }
    int64_t numerator = (int64_t)(angle-lowAngle)*(highUs-lowUs);
    long denominator = highAngle-lowAngle;
    if (denominator < 0) { denominator = -denominator; numerator = -numerator; }
    pulse = lowUs + (numerator + denominator/2)/denominator;
    if (checkOnly) {
      uint8_t index = pinIndex(pin);
      if (!bodyConfigured[index] || pulse < bodyMin[index] || pulse > bodyMax[index]) {
        reply.println(F("ERR,BODY_PROFILE")); return;
      }
      reply.print(F("CALC,")); reply.print(pin); reply.print(','); reply.println(pulse);
      return;
    }
  } else if (strcmp(command, "SET") || extra || !number(pulseText, pulse) || pulse < MIN_PULSE_US || pulse > MAX_PULSE_US) {
    reply.println(F("ERR,COMMAND_OR_PULSE")); return;
  }
  const uint8_t index = pinIndex(pin);
  if (!bodyConfigured[index] || pulse < bodyMin[index] || pulse > bodyMax[index]) {
    reply.println(F("ERR,BODY_PROFILE")); return;
  }
  Servo &servo = servos[index];
  if (!servo.attached() && pulse != bodyHome[index]) {
    reply.println(F("ERR,HOME_REQUIRED")); return;
  }
  // Preload the requested pulse before attaching, avoiding a default-center pulse.
  servo.writeMicroseconds(pulse);
  if (!servo.attached()) servo.attach(PINS[index], MIN_PULSE_US, MAX_PULSE_US);
  servo.writeMicroseconds(pulse);
  commandedUs[index] = pulse;
  contact();
  reply.print(F("OK,")); reply.print(pin); reply.print(','); reply.println(pulse);
}
void receive(char *line) {
  if (*line != '@') {
    if (!strcmp(line,"ALL_OFF")) {
      cacheValid = false;
      allOff();
      invalidateProfiles();
      contact();
      reply.println(F("ALL_OFF"));
      return;
    }
    if (strcmp(line,"PING") && strcmp(line,"VERSION") && strcmp(line,"BOARD") &&
        strcmp(line,"STATUS") && strcmp(line,"SAFETY") && strcmp(line,"FACE_STATUS") &&
        strcmp(line,"FACE_MOTION") && strcmp(line,"HAND_MOTION")) {
      reply.println(F("ERR,FRAME_REQUIRED")); return;
    }
    process(line);
    return;
  }
  char *star = strrchr(line, '*');
  if (!star || strlen(star+1) != 4) return;
  for (char *p = star+1; *p; ++p) {
    if (!((*p >= '0' && *p <= '9') || (*p >= 'A' && *p <= 'F') || (*p >= 'a' && *p <= 'f'))) return;
  }
  char *end;
  unsigned long expected = strtoul(star+1, &end, 16);
  if (*end) return;
  *star = 0;
  requestCrc = crc16(line+1);
  if (requestCrc != expected) return; // Corrupt command never reaches a servo.
  char *comma = strchr(line+1, ',');
  if (!comma) return;
  *comma = 0;
  long sequence;
  if (!number(line+1,sequence) || sequence < 0 || sequence > 65535) return;
  char *payload = comma+1;
  framedReply = true; replySequence = sequence;
  bool control = !strcmp(payload,"ALL_OFF") || !strncmp(payload,"SET,",4) ||
                 !strncmp(payload,"ANGLE,",6) || !strncmp(payload,"OFF,",4) || !strncmp(payload,"HANDS,",6) ||
                 !strcmp(payload,"HANDS_HOME") || !strcmp(payload,"HANDS_OFF") ||
                 !strncmp(payload,"HAND_SET,",9) || !strncmp(payload,"HAND_OFF,",9) ||
                 !strncmp(payload,"PROFILE_",8) ||
                 !strncmp(payload,"FACE_POSE,",10) || !strcmp(payload,"FACE_OFF") ||
                 !strncmp(payload,"FACE_OFF,",9);
  cacheReply = false;
  if (sequence == 0 && strcmp(payload,"HEARTBEAT")) {
    reply.println(F("ERR,RESERVED_SEQUENCE"));
  } else if (control && cacheValid && sequence == lastSequence) {
    if (requestCrc == lastRequestCrc) { contact(); sendFrame(sequence,cachedReply); }
    else reply.println(F("ERR,SEQUENCE_REUSE"));
  } else if (control && cacheValid && (uint16_t)(sequence-lastSequence) >= 32768) {
    reply.println(F("ERR,STALE_SEQUENCE"));
  } else {
    cacheReply = control;
    process(payload);
  }
  framedReply = false; cacheReply = false;
}
void setup() {
  Wire.begin(); Wire.setClock(100000); Wire.setWireTimeout(25000, true);
  allOff();
  faceInit();
  Serial.begin(BAUD);
  lastContact = millis();
  Serial.println(F("BOOT,ALL,V4"));
  wdt_enable(WDTO_1S);
}
void loop() {
  wdt_reset();
  if ((length || overflow) && millis() - lastByteAt > FRAME_TIMEOUT_MS) {
    length = 0; overflow = false; discardPartial = true;
  }
  uint8_t budget = SERIAL_BYTE_BUDGET;
  while (budget-- && Serial.available()) {
    char c = Serial.read();
    lastByteAt = millis();
    if (c == '\n' || c == '\r') {
      if (overflow) Serial.println(F("ERR,TOO_LONG"));
      else if (length) { buffer[length] = 0; receive(buffer); }
      length = 0; overflow = false; discardPartial = false;
    } else if (discardPartial) {
      if (c == '@') { discardPartial = false; buffer[0] = c; length = 1; }
    } else if (c < 32 || c > 126) {
      overflow = true;
    } else if (!overflow) {
      if (length < sizeof(buffer) - 1) buffer[length++] = c;
      else overflow = true;
    }
  }
  faceTick();
  handTick();
  if (watchdogArmed && millis() - lastContact > TIMEOUT_MS) {
    bool active = false;
    for (uint8_t i = 0; i < COUNT; ++i) active |= servos[i].attached();
    for (uint8_t i = 0; i < 12; ++i) active |= handServos[i].attached();
    for (uint8_t i = 0; i < FACE_COUNT; ++i) active |= faceOn[i];
    allOff();
    invalidateProfiles();
    cacheValid = false;
    watchdogArmed = false;
    if (active) Serial.println(F("TIMEOUT,ALL_OFF"));
  }
}
