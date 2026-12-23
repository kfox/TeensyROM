// SPDX-License-Identifier: MIT
// The D64/D71/D81 engine that the GEOS support, the TR block device and VDrive share (docs/Architecture/Disk-Images.md).
// The firmware builds every .ino and the headers they include as one translation unit, and so does each host
// harness, so the code comes in once, here, behind the guard.
#pragma once
#ifdef ARDUINO
#include <avr/pgmspace.h>
#ifndef VD_COLD
#define VD_COLD FLASHMEM
#endif
#ifndef D64_FLASH
#define D64_FLASH PROGMEM
#endif
#else
#define FLASHMEM
#endif

#include "d64.h"
#include "d64.c"
#include <strings.h>

#define DNP_EXTENSION ".dnp"

// Opens an image of exactly one of the kinds the engine knows. Only the name tells a CMD native partition from the others.
VD_COLD static inline int DiskImageOpen(d64_t *Disk, d64_read_fn Read, void *Context, uint64_t Size, const char *Name)
{
   size_t Length = strlen(Name), Extension = strlen(DNP_EXTENSION);

   if (Size > SIZE_MAX) return -1;
   if (Length > Extension && !strcasecmp(Name + Length - Extension, DNP_EXTENSION)) return d64_open_dnp(Disk, Read, Context, (size_t)Size);
   return d64_open_exact(Disk, Read, Context, (size_t)Size);
}
