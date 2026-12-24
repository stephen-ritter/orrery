/* TCP port selection shared by the link apps (gs_tcp, cf_tcp, sbn_link). */
#ifndef ORRERY_PORT_H
#define ORRERY_PORT_H

#include <errno.h>
#include <stdint.h>
#include <stdlib.h>

/* \p Text as a port in 1..65535, or \p Default if it is empty, partly numeric or out of range. */
static inline uint16_t ORRERY_ParsePort(const char *Text, uint16_t Default)
{
    char *End = NULL;
    long  Value;

    if (Text == NULL || Text[0] == '\0')
    {
        return Default;
    }
    errno = 0;
    Value = strtol(Text, &End, 10);
    if (errno != 0 || End == Text || *End != '\0' || Value <= 0 || Value > 65535)
    {
        return Default;
    }
    return (uint16_t)Value;
}

/* The port named by environment variable \p EnvName, or \p Default (see ORRERY_ParsePort). */
static inline uint16_t ORRERY_PortFromEnv(const char *EnvName, uint16_t Default)
{
    return ORRERY_ParsePort(getenv(EnvName), Default);
}

#endif /* ORRERY_PORT_H */
