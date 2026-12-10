/*
 * cam: orrery camera payload command surface.
 *
 * The smallest honest flight software for a commanded camera: the ground points
 * the camera (shutter, render rate), this app validates, remembers, and
 * forwards each accepted command to the sim through bsk_link. It is a
 * forwarder, not a supervisor - the app that commands does not grade its own
 * delivery. The sim's CONFIRMED state (shutter in use, rate in use, images
 * captured) rides the BSK_LINK/CamState registry row, and the ground screens
 * the pair: CAM_HK.RenderRateCmd against CamState.RenderRateS. Divergence is
 * the defect class, not an ack this lockstep would have to wait on - image
 * traffic never gates the physics (v1 rule, unchanged).
 *
 * Commands:
 *   CAM_CMD         FC 0 NOOP
 *                   FC 1 is retired: /cf/manifest.txt, the store's
 *                   requestable inventory, is published by the store itself.
 *                   bsk_link writes it beside its catalog - at the boot
 *                   census and at every mutation it performs - because the
 *                   app that admits, lands, and recycles files is the only
 *                   author who can never be behind its own story. The format
 *                   is unchanged (CSV, header path,size_bytes,created_utc,
 *                   FULL paths, creation order), and the ground still
 *                   requests it through FCS_CFDP_DOWN like any other file:
 *                   inventory is a file too, so the file path stays the only
 *                   data plane. A stray FC 1 takes the invalid-function-code
 *                   path: counted, named, refused.
 *   CAM_SET_CONFIG  upload shutter + camera id + render rate (own packet,
 *                   payload command per the SetGain rule: arguments need a
 *                   real payload or codegen loses them)
 *   CAM_CMD         FC 2 SNAP - the shutter pulse: forward one config frame
 *                   with the Pulse edge set, so the sim opens the shutter
 *                   (if closed), sends the NEXT capture to the store outside
 *                   the record cadence, and restores. No arguments: the camera
 *                   is the one already commanded, at the rate already set.
 *                   Accepted only once a camera exists (CameraId >= 1); it
 *                   counts SnapshotCmds, the ask half of the divergence pair
 *                   beside CamState.Snapshots, the delivery half.
 *   CAM_SEND_HK     housekeeping on the scheduler tick
 *
 * Why the validation here is strict: an early spike proved the sim
 * door writes the module's live fields and vizInterface gates image requests
 * on a renderRate modulo - zero divides by zero inside Basilisk, and the
 * flights proved every OTHER value is live, reversible, and digest-
 * neutral. A knob that can crash the vehicle is not a knob, so a refused
 * command is a feature, reported on EVS and in CommandErrorCounter.
 *
 * The sensor frame subscription is READ-ONLY stamping: it gives every
 * forwarded config the sim time and frame it rode, so the sim can attribute
 * a device-state change to the command instant. cam answers nothing and
 * joins no barrier.
 */

#ifndef CAM_APP_H
#define CAM_APP_H

#include "cfe.h"
#include "orrery_bus_msg.h"
#include "orrery_msgids.h"

/** Command/data pipe depth (1 Hz sensor frames + a handful of commands). */
#define CAM_PIPE_DEPTH 8

/** SB receive timeout in ms. */
#define CAM_SB_TIMEOUT 500

/**
 * Render-rate bounds for SET_CONFIG uploads, seconds. The lower bound is the
 * rule (zero is a divide-by-zero in the render modulo, not a config); the
 * upper bound only rejects nonsense - one image per hour is a dead payload,
 * not a payload with opinions. / */
#define CAM_RENDER_RATE_MAX 3600.0

typedef struct
{
    CFE_SB_PipeId_t Pipe;

    /* The commanded view (the confirmed view is CamState's job). Until the
     * first accepted SET_CONFIG, CameraId is 0 and Shutter/RenderRateCmd
     * carry NO meaning about the device - the app cannot know what TOML
     * boot-loaded, and guessing either way would be a lie with a label on
     * it. The sentinel, not the zeros, is the statement. */
    uint8  Shutter;          /* last commanded (1 open)                     */
    uint8  CameraId;         /* 0 = never configured this boot              */
    double RenderRateCmd;    /* last commanded image interval [s]           */

    uint32 CommandCounter;
    uint32 CommandErrorCounter;
    uint32 ConfigFramesForwarded;  /* accepted configs egressed to the sim  */
    uint32 ConfigFwdFailCount;     /* publishes that never reached bsk_link */
    uint32 SnapshotsCmds;          /* SNAP pulses accepted: the ask half of the
                                    * divergence pair with CamState.Snapshots */

    /* Pass-through records (read-only): RECORDED is what the sim's
     * store outlet sent (CamState), STORED is what bsk_link reassembled into
     * /cf/img (CamStorage). Neither is this app's own doing - the four-number
     * report exists so their divergence, not its prose, names the defect. */
    uint64 FramesRecorded;
    uint64 FilesStored;
    uint64 FilesTransferred; /* CF EOT count: files CF closed clean, TX */

    /* Read-only stamping from the sensor feed (never a rule input). */
    double LastSimTimeS;
    uint64 LastFrame;

    CamHkTlm_t HkTlm;
} CAM_AppData_t;

extern CAM_AppData_t CAM_AppData;

void CAM_AppMain(void);

#endif /* CAM_APP_H */
