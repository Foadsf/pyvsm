/* What the loader asks before it uses the library. GPL-3.0-or-later. */
#include "pvcore.h"

#ifndef PV_SOURCES
#define PV_SOURCES "unknown"
#endif

PV_API int pv_abi(void)
{
    return PV_ABI;
}

/* A digest of the C sources, so that a library from older sources is not used. */
PV_API const char *pv_sources(void)
{
    return PV_SOURCES;
}
