#pragma once
#include <Arduino.h>

void   hmacSha256(const uint8_t* key, size_t keyLen, const uint8_t* msg, size_t msgLen, uint8_t out[32]);
void   sha256(const uint8_t* data, size_t len, uint8_t out[32]);
String toHex(const uint8_t* data, size_t len);
bool   fromHex(const char* hex, uint8_t* out, size_t outLen);   // hex must be exactly 2*outLen chars
// First 8 bytes of SHA-256, as 16 hex chars. Lets the app confirm a secret without echoing it.
String fingerprint(const uint8_t* data, size_t len);
