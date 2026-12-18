/**
 * The globe view's CesiumJS scene: Earth styles, spacecraft, trails, stations and the camera
 * frames. Everything it loads is served with the app from /cesium; it never uses Cesium
 * ion or an outside imagery server.
 *
 * World coordinates are the Earth-fixed frame of the simulation (`pfix · r`). The inertial
 * and RIC frames move the camera with that frame instead of moving the spacecraft.
 */
import * as Cesium from 'cesium'
import 'cesium/Build/Cesium/Widgets/CesiumWidget/CesiumWidget.css'
import { mesh } from 'topojson-client'
import type { GeometryCollection, Topology } from 'topojson-specification'
import countries from 'world-atlas/countries-50m.json'
import { apply, applyT, cross, densify, dot, fromRic, splitAtSeams, norm, normalize, ricBasis, scale, sub, toRic, type Mat3, type Vec3 } from './math'
import { BODY_ARROWS, cameraArrow, MOON_ARROW, RIC_ARROWS, SUN_ARROW, type ArrowSpec } from './arrows'
import { covers, drawable, pointNear, pointsBetween, type PathFeed, type PathSet } from './paths'
import { relativeAtRow, relativeNow } from './relative'
import { epochDate } from './time'
import type { PathQuery } from '@/api/types'
import type { Track } from './track'

;(window as unknown as { CESIUM_BASE_URL: string }).CESIUM_BASE_URL = '/cesium/'

export type EarthStyle = 'dark' | 'muted' | 'natural'
export type ViewFrame = 'fixed' | 'inertial' | 'ric'

export interface SceneOptions {
  style: EarthStyle
  frame: ViewFrame
  trails: boolean
  labels: boolean
  stations: boolean
  /** Keys of the arrows (`globe/arrows`) left out at the selected spacecraft. */
  hiddenArrows: string[]
  grid: boolean
  /** Sim seconds of history each trail shows. */
  trailSeconds: number
}

export const SPACECRAFT_COLORS = ['#5fb3ff', '#ffb454', '#7ee787', '#ff7b9c', '#c49bff', '#4fd6c8', '#f2cc60', '#ff8a5b']

const LINE = '#a8d8ff'
const STATION = '#4fd1c5'
/** Half a pixel, as a fraction of the distance it is seen from, per pixel of field of view. */
const HALF_PIXEL = 0.5
/** Wall seconds of playback a trail set is fetched for, and how long before its end (at most half) it is refreshed. */
const EYE_AHEAD_S = 5
const LOOK_AHEAD_S = 2
/** The furthest sim seconds ahead a trail request reaches. */
const MAX_AHEAD_S = 7200

interface Picked {
  kind: 'spacecraft'
  index: number
}

const asCartesian = (v: Vec3) => new Cesium.Cartesian3(v[0], v[1], v[2])
const color = (css: string, alpha = 1) => Cesium.Color.fromCssColorString(css).withAlpha(alpha)

/** The rotation whose columns are `x`, `y` and `z`, placed at `origin`. */
function frameMatrix(x: Vec3, y: Vec3, z: Vec3, origin: Vec3): Cesium.Matrix4 {
  const rotation = new Cesium.Matrix3(x[0], y[0], z[0], x[1], y[1], z[1], x[2], y[2], z[2])
  return Cesium.Matrix4.fromRotationTranslation(rotation, asCartesian(origin))
}

export class GlobeScene {
  readonly widget: Cesium.CesiumWidget
  private readonly scene: Cesium.Scene
  private readonly points: Cesium.PointPrimitiveCollection
  private readonly labels: Cesium.LabelCollection
  private readonly lines: Cesium.PolylineCollection
  private readonly handler: Cesium.ScreenSpaceEventHandler
  private trails: Cesium.Polyline[] = []
  /** Reduced trail paths in the frame shown; null draws no trails. */
  private feed: PathFeed | null = null
  private rate = 0
  private leads: Cesium.Polyline[] = []
  private craft: Cesium.PointPrimitive[] = []
  private craftLabels: Cesium.Label[] = []
  private stationPoints: Cesium.PointPrimitive[] = []
  private stationLabels: Cesium.Label[] = []
  private accessLines = new Map<string, Cesium.Polyline>()
  /** The arrows at the selected spacecraft, by `ArrowSpec` key. */
  private arrows = new Map<string, { spec: ArrowSpec; line: Cesium.Polyline; label: Cesium.Label }>()
  private coast: Cesium.PolylineCollection | null = null
  private graticule: Cesium.PolylineCollection | null = null
  private imagery: Cesium.ImageryLayer | null = null
  private imageryProvider: Promise<Cesium.ImageryProvider> | null = null
  private track: Track | null = null
  private options: SceneOptions
  private epoch = Cesium.JulianDate.fromIso8601('2000-01-01T12:00:00Z')
  private selected: number | null = null
  private tracking: number | null = null
  private reference = 0
  /** Spacecraft left out of the RIC frame; the reference is always drawn. */
  private ricHidden = new Set<number>()
  private cameraFrame: string | null = null
  /** Set by a new track: the next update puts the camera above the reference spacecraft. */
  private home = false
  private destroyed = false

  constructor(
    container: HTMLElement,
    options: SceneOptions,
    private readonly events: {
      select: (index: number | null) => void
      track: (index: number) => void
      error: (message: string) => void
    },
  ) {
    this.options = { ...options }
    this.widget = new Cesium.CesiumWidget(container, {
      baseLayer: false,
      terrainProvider: new Cesium.EllipsoidTerrainProvider(),
      requestRenderMode: true,
      maximumRenderTimeChange: Number.POSITIVE_INFINITY,
      shouldAnimate: false,
      useBrowserRecommendedResolution: true,
      showRenderLoopErrors: false,
    })
    this.scene = this.widget.scene
    const scene = this.scene
    scene.renderError.addEventListener((_: Cesium.Scene, error: unknown) => {
      this.events.error(`The globe view stopped drawing: ${error instanceof Error ? error.message : String(error)}`)
    })
    scene.backgroundColor = Cesium.Color.BLACK
    scene.sun!.show = false
    scene.moon!.show = false
    scene.fog.enabled = false
    scene.globe.showGroundAtmosphere = false
    scene.globe.dynamicAtmosphereLightingFromSun = false
    scene.screenSpaceCameraController.minimumZoomDistance = 5
    scene.screenSpaceCameraController.maximumZoomDistance = 2e8
    this.points = scene.primitives.add(new Cesium.PointPrimitiveCollection())
    this.lines = scene.primitives.add(new Cesium.PolylineCollection())
    this.labels = scene.primitives.add(new Cesium.LabelCollection())
    this.handler = new Cesium.ScreenSpaceEventHandler(scene.canvas)
    this.handler.setInputAction((e: Cesium.ScreenSpaceEventHandler.PositionedEvent) => {
      this.events.select(this.pick(e.position))
    }, Cesium.ScreenSpaceEventType.LEFT_CLICK)
    this.handler.setInputAction((e: Cesium.ScreenSpaceEventHandler.PositionedEvent) => {
      const index = this.pick(e.position)
      if (index !== null) this.events.track(index)
    }, Cesium.ScreenSpaceEventType.LEFT_DOUBLE_CLICK)
    this.buildGraticule()
    this.buildCoastlines()
    this.applyStyle()
    scene.camera.setView({ destination: Cesium.Cartesian3.fromDegrees(-40, 25, 2.6e7) })
  }

  destroy(): void {
    if (this.destroyed) return
    this.destroyed = true
    this.handler.destroy()
    this.widget.destroy()
  }

  /** Show a new track: one point, label and trail per spacecraft, and its stations. */
  setTrack(track: Track): void {
    this.track = track
    this.points.removeAll()
    this.labels.removeAll()
    this.lines.removeAll()
    this.accessLines.clear()
    const parsed = epochDate(track.header.epoch)
    this.epoch = parsed ? Cesium.JulianDate.fromDate(parsed) : Cesium.JulianDate.fromIso8601('2000-01-01T12:00:00Z')
    const font = '500 12px Inter, system-ui, sans-serif'
    this.craft = track.header.spacecraft.map((_, k) =>
      this.points.add({
        pixelSize: 9,
        color: color(SPACECRAFT_COLORS[k % SPACECRAFT_COLORS.length]),
        outlineColor: Cesium.Color.BLACK,
        outlineWidth: 2,
        id: { kind: 'spacecraft', index: k } satisfies Picked,
      }),
    )
    this.craftLabels = track.header.spacecraft.map((name, k) =>
      this.labels.add({
        position: Cesium.Cartesian3.ZERO,
        text: name,
        font,
        fillColor: color(SPACECRAFT_COLORS[k % SPACECRAFT_COLORS.length]),
        outlineColor: Cesium.Color.BLACK,
        outlineWidth: 3,
        style: Cesium.LabelStyle.FILL_AND_OUTLINE,
        pixelOffset: new Cesium.Cartesian2(10, -10),
        horizontalOrigin: Cesium.HorizontalOrigin.LEFT,
        id: { kind: 'spacecraft', index: k } satisfies Picked,
      }),
    )
    this.trails = track.header.spacecraft.map((_, k) =>
      this.lines.add({
        width: 1.6,
        material: Cesium.Material.fromType('Color', {
          color: color(SPACECRAFT_COLORS[k % SPACECRAFT_COLORS.length], 0.85),
        }),
      }),
    )
    this.leads = track.header.spacecraft.map((_, k) =>
      this.lines.add({
        width: 1.2,
        material: Cesium.Material.fromType('PolylineDash', {
          color: color(SPACECRAFT_COLORS[k % SPACECRAFT_COLORS.length], 0.45),
          dashLength: 12,
        }),
      }),
    )
    this.stationPoints = track.header.stations.map((s) =>
      this.points.add({
        position: Cesium.Cartesian3.fromDegrees(s.lon_deg, s.lat_deg, s.alt_m),
        pixelSize: 7,
        color: color(STATION),
        outlineColor: Cesium.Color.BLACK,
        outlineWidth: 1.5,
      }),
    )
    this.stationLabels = track.header.stations.map((s) =>
      this.labels.add({
        position: Cesium.Cartesian3.fromDegrees(s.lon_deg, s.lat_deg, s.alt_m),
        text: s.name,
        font: '500 11px Inter, system-ui, sans-serif',
        fillColor: color(STATION, 0.9),
        outlineColor: Cesium.Color.BLACK,
        outlineWidth: 3,
        style: Cesium.LabelStyle.FILL_AND_OUTLINE,
        pixelOffset: new Cesium.Cartesian2(8, 8),
        horizontalOrigin: Cesium.HorizontalOrigin.LEFT,
      }),
    )
    this.arrows.clear()
    const specs = [
      ...BODY_ARROWS,
      ...RIC_ARROWS,
      SUN_ARROW,
      MOON_ARROW,
      ...(track.header.cameras ?? []).map((_, i) => cameraArrow(track.header, i)),
    ]
    for (const spec of specs) {
      const width = spec.group === 'body' ? 6 : spec.group === 'ric' ? 5 : 4
      const line = this.lines.add({
        width,
        show: false,
        material: Cesium.Material.fromType('PolylineArrow', { color: color(spec.color, spec.group === 'ric' ? 0.85 : 1) }),
      })
      const label = this.labels.add({
        position: Cesium.Cartesian3.ZERO,
        text: spec.label,
        show: false,
        font: '600 12px Inter, system-ui, sans-serif',
        fillColor: color(spec.color),
        outlineColor: Cesium.Color.BLACK,
        outlineWidth: 3,
        style: Cesium.LabelStyle.FILL_AND_OUTLINE,
        disableDepthTestDistance: Number.POSITIVE_INFINITY,
      })
      this.arrows.set(spec.key, { spec, line, label })
    }
    this.cameraFrame = null
    this.tracking = null
    this.home = true
  }

  setOptions(options: SceneOptions): void {
    const styleChanged = options.style !== this.options.style || options.grid !== this.options.grid
    if (options.frame !== this.options.frame) this.cameraFrame = null
    this.options = { ...options }
    if (styleChanged) this.applyStyle()
  }

  /** Highlight spacecraft `index`, which is also the RIC frame's reference. */
  setSelected(index: number | null): void {
    this.selected = index
    if (index !== null && index !== this.reference) {
      this.reference = index
      if (this.options.frame === 'ric') this.cameraFrame = null
    }
  }

  /** Keep the camera on spacecraft `index` until {@link release}. */
  follow(index: number): void {
    this.tracking = index
    this.reference = index
    this.cameraFrame = null
  }

  release(): void {
    if (this.tracking === null) return
    this.tracking = null
    this.cameraFrame = null
  }

  /** Sim seconds per wall second playback moves at, so trail paths are fetched far enough ahead. */
  setRate(rate: number): void {
    this.rate = Math.abs(rate)
  }

  /** Draw trails from the path sets `feed` fetches for this scene. */
  setPaths(feed: PathFeed): void {
    this.feed = feed
  }

  /** Leave spacecraft `indices` out of the RIC frame. */
  setRicHidden(indices: Iterable<number>): void {
    this.ricHidden = new Set(indices)
  }

  /** Stop following and put the camera back over the whole Earth. */
  showEarth(): void {
    this.tracking = null
    this.cameraFrame = null
    this.home = true
  }

  get followed(): number | null {
    return this.tracking
  }

  /** Draw the state at sim time `t` and render one frame. */
  update(t: number): void {
    const track = this.track
    if (this.destroyed || !track || !track.holds(t)) return
    const o = this.options
    const pfix = track.pfix(t)
    const states = track.header.spacecraft.map((_, k) => track.state(k, t))
    const fixed = states.map((s) => apply(pfix, s.r))
    this.widget.clock.currentTime = Cesium.JulianDate.addSeconds(this.epoch, t, new Cesium.JulianDate())
    if (o.style === 'natural') {
      const sun = normalize(apply(pfix, track.sun(t)))
      this.scene.light = new Cesium.DirectionalLight({ direction: asCartesian(scale(sun, -1)) })
    }

    const ref = Math.min(this.reference, states.length - 1)
    const refBasis = ricBasis(states[ref].r, states[ref].v)
    // The camera moves to time `t` first: trail requests are made for where it is now.
    this.placeCamera(pfix, states, fixed, ref, refBasis)
    const set = o.trails ? this.requestPaths(t, ref, pfix, refBasis, states, fixed) : null
    states.forEach((_, k) => {
      const position = asCartesian(fixed[k])
      const point = this.craft[k]
      const shown = o.frame !== 'ric' || k === ref || !this.ricHidden.has(k)
      point.show = shown
      point.position = position
      const chosen = k === this.selected
      point.pixelSize = chosen ? 13 : 9
      point.outlineColor = chosen ? Cesium.Color.WHITE : Cesium.Color.BLACK
      const label = this.craftLabels[k]
      label.position = position
      label.show = o.labels && shown
      this.trails[k].show = o.trails && shown
      this.leads[k].show = false
      if (o.trails && shown && set) this.drawTrail(set, k, t, pfix, refBasis, states[ref].r)
      else this.trails[k].show = false
    })

    this.drawStations(t, fixed)
    this.drawArrows(t, pfix, states, fixed)
    this.scene.requestRender()
  }

  /** Ask for trail paths that fit the frame, time and camera; return the set to draw, if any. */
  private requestPaths(
    t: number,
    ref: number,
    pfix: Mat3,
    refBasis: ReturnType<typeof ricBasis>,
    states: ReturnType<Track['state']>[],
    fixed: Vec3[],
  ): PathSet | null {
    const track = this.track!
    const feed = this.feed
    if (!feed || !track.span) return null
    const o = this.options
    const frame = o.frame
    const camera = this.scene.camera.positionWC
    const world: Vec3 = [camera.x, camera.y, camera.z]
    const inFrame = (p: Vec3): Vec3 =>
      frame === 'fixed' ? p : frame === 'inertial' ? applyT(pfix, p) : toRic(refBasis, sub(applyT(pfix, p), states[ref].r))
    const eye = inFrame(world)
    const nearest = Math.max(1, Math.min(...fixed.map((p) => norm(sub(p, world)))))
    const [first, last] = track.span
    const needStart = Math.max(first, t - o.trailSeconds)
    const needEnd = Math.min(last, t + o.trailSeconds / 2)
    const sameFrame = (s: PathSet): boolean => s.query.frame === frame && (frame !== 'ric' || s.query.ref === ref)
    const usable = (s: PathSet): boolean => sameFrame(s) && covers(s, track, needStart, needEnd)
    const follow = this.following(t, eye, frame, fixed)
    // A set made for a following camera fits while the camera keeps its offset, for a while yet.
    const fits = (s: PathSet): boolean => {
      if (!usable(s) || !s.query.eye) return false
      if (!follow) return norm(sub(s.query.eye, eye)) <= nearest / 3
      const f = s.query.follow
      if (!f || f.k !== follow.k || norm(sub(f.offset, follow.offset)) > nearest / 3) return false
      const soon = Math.min(this.rate * LOOK_AHEAD_S, (f.until - f.since) / 2)
      return t >= f.since && Math.min(last, t + soon) <= f.until
    }
    const frustum = this.scene.camera.frustum as Cesium.PerspectiveFrustum
    const angle = (HALF_PIXEL * (frustum.fovy ?? 1)) / Math.max(1, this.scene.canvas.clientHeight)
    const margin = Math.min(o.trailSeconds / 2, 300)
    // Ahead by a few seconds of playback, so a set lasts a while at any speed.
    const until = needEnd + Math.min(Math.max(margin, this.rate * EYE_AHEAD_S), MAX_AHEAD_S)
    feed.want(
      { frame, ref, since: Math.max(first, needStart - margin), until, angle, eye, follow },
      fits,
      Math.min(until, last),
    )
    // A set in another frame or that starts too late draws nothing rather than a wrong line;
    // the lead stops at the last held row until a set reaches further.
    const current = feed.current
    return current && sameFrame(current) && drawable(current, track, needStart, t) ? current : null
  }

  /**
   * While the camera follows a spacecraft in playback, its offset from that spacecraft and the
   * sim time span the next few seconds of playback cover.
   */
  private following(t: number, eye: Vec3, frame: PathQuery['frame'], fixed: Vec3[]): PathQuery['follow'] {
    const k = this.tracking
    const track = this.track!
    if (k === null || frame === 'ric' || this.rate <= 0) return undefined
    const until = Math.min(track.span![1], t + Math.min(this.rate * EYE_AHEAD_S, MAX_AHEAD_S))
    if (frame === 'inertial') return { k, offset: sub(eye, track.state(k, t).r), since: t, until }
    // Following in the fixed frame keeps the offset east-north-up.
    const up = normalize(fixed[k])
    const east = normalize(cross([0, 0, 1], up))
    const d = sub(eye, fixed[k])
    return { k, offset: [dot(d, east), dot(d, cross(up, east)), dot(d, up)], since: t, until }
  }

  private drawTrail(set: PathSet, k: number, t: number, pfix: Mat3, refBasis: ReturnType<typeof ricBasis>, refR: Vec3): void {
    const track = this.track!
    const o = this.options
    const ref = this.reference
    /** Spacecraft `k` at time `at` in the frame shown, from the held rows. */
    const exact = (at: number): Vec3 => {
      if (o.frame === 'fixed') return apply(track.pfix(at), track.state(k, at).r)
      if (o.frame === 'inertial') return track.state(k, at).r
      return relativeNow(track, ref, k, at).ric
    }
    const atRow = (i: number): Vec3 => {
      if (o.frame === 'fixed') return apply(track.pfixAt(i), track.stateAt(k, i).r)
      if (o.frame === 'inertial') return track.stateAt(k, i).r
      return relativeAtRow(track, ref, k, i)
    }
    const toWorld = (p: Vec3): Cesium.Cartesian3 => {
      if (o.frame === 'fixed') return asCartesian(p)
      if (o.frame === 'inertial') return asCartesian(apply(pfix, p))
      return asCartesian(apply(pfix, add3(refR, fromRic(refBasis, p))))
    }
    const from = Math.max(t - o.trailSeconds, track.start!)
    const leadEnd = Math.min(t + o.trailSeconds / 2, track.end!)
    const past = pointsBetween(set, track, k, from, t, atRow)
    const future = leadEnd > t ? pointsBetween(set, track, k, t, leadEnd, atRow) : []
    const now = exact(t)
    const tail = pointNear(set, track, k, from, exact)
    this.trails[k].positions = [...(tail ? [tail] : []), ...past.map((q) => q.p), now].map(toWorld)
    const known = track.holds(leadEnd) || leadEnd <= set.dataEnd
    const end = leadEnd > t && known ? pointNear(set, track, k, leadEnd, exact) : null
    this.leads[k].show = leadEnd > t
    if (leadEnd > t) this.leads[k].positions = [now, ...future.map((q) => q.p), ...(end ? [end] : [])].map(toWorld)
  }

  private drawStations(t: number, fixed: Vec3[]): void {
    const show = this.options.stations
    this.stationPoints.forEach((p) => (p.show = show))
    this.stationLabels.forEach((l) => (l.show = show && this.options.labels))
    const live = new Set<string>()
    if (show) {
      for (const [s, k] of this.track!.access(t)) {
        const key = `${s}:${k}`
        live.add(key)
        let line = this.accessLines.get(key)
        if (!line) {
          line = this.lines.add({
            width: 1.4,
            material: Cesium.Material.fromType('PolylineDash', { color: color(STATION, 0.8), dashLength: 10 }),
          })
          this.accessLines.set(key, line)
        }
        line.show = true
        line.positions = [this.stationPoints[s].position, asCartesian(fixed[k])]
      }
    }
    for (const [key, line] of this.accessLines) if (!live.has(key)) line.show = false
  }

  /** The selected spacecraft's arrows, sized to the camera's distance from it. */
  private drawArrows(t: number, pfix: Mat3, states: ReturnType<Track['state']>[], fixed: Vec3[]): void {
    const k = this.selected
    const hidden = new Set(this.options.hiddenArrows)
    if (k === null || !this.track) {
      for (const a of this.arrows.values()) a.line.show = a.label.show = false
      return
    }
    const track = this.track
    const state = states[k]
    const origin = fixed[k]
    const distance = Cesium.Cartesian3.distance(this.scene.camera.positionWC, asCartesian(origin))
    const length = Math.max(distance * 0.07, 0.5)
    // Row i of [BN] is body axis i in the inertial frame.
    const row = (i: number): Vec3 => [state.dcm[3 * i], state.dcm[3 * i + 1], state.dcm[3 * i + 2]]
    const basis = ricBasis(state.r, state.v)
    const moon = track.moon(t)
    const sun = track.sun(t)
    /** Each arrow's inertial unit direction and length scale, or null when it does not apply. */
    const direction = (spec: ArrowSpec): [Vec3, number] | null => {
      switch (spec.key) {
        case 'body-x':
          return [row(0), 1]
        case 'body-y':
          return [row(1), 1]
        case 'body-z':
          return [row(2), 1]
        case 'ric-r':
          return [basis.r, 1.3]
        case 'ric-i':
          return [basis.i, 1.3]
        case 'ric-c':
          return [basis.c, 1.3]
        case 'sun':
          return [normalize(sub(sun, state.r)), 1.7]
        case 'moon':
          return moon ? [normalize(sub(moon, state.r)), 1.7] : null
      }
      const cam = track.header.cameras?.[Number(spec.key.slice('camera:'.length))]
      if (!cam || cam.spacecraft !== k) return null
      const b = cam.boresight_B
      return [add3(add3(scale(row(0), b[0]), scale(row(1), b[1])), scale(row(2), b[2])), 1.7]
    }
    for (const { spec, line, label } of this.arrows.values()) {
      const d = hidden.has(spec.key) ? null : direction(spec)
      line.show = label.show = d !== null
      if (!d) continue
      const along = apply(pfix, d[0])
      line.positions = [asCartesian(origin), asCartesian(add3(origin, scale(along, length * d[1])))]
      label.position = asCartesian(add3(origin, scale(along, length * d[1] * 1.1)))
    }
  }

  /** Move the camera with the chosen frame; a new frame starts from a sensible offset. */
  private placeCamera(
    pfix: Mat3,
    states: ReturnType<Track['state']>[],
    fixed: Vec3[],
    ref: number,
    basis: ReturnType<typeof ricBasis>,
  ): void {
    const camera = this.scene.camera
    const frame = this.options.frame
    const k = this.tracking
    const key = `${frame}:${frame === 'ric' ? ref : (k ?? '-')}`
    const home = this.home
    const fresh = key !== this.cameraFrame || home
    this.cameraFrame = key
    this.home = false
    const ex = apply(pfix, [1, 0, 0])
    const ey = apply(pfix, [0, 1, 0])
    const ez = apply(pfix, [0, 0, 1])
    let transform: Cesium.Matrix4
    let range: number
    if (frame === 'ric') {
      // Local x in-track, y cross-track, z radial, so "up" on screen is away from Earth.
      transform = frameMatrix(apply(pfix, basis.i), apply(pfix, basis.c), apply(pfix, basis.r), fixed[ref])
      range = formationRange(states, ref, (k) => !this.ricHidden.has(k))
      if (fresh) camera.lookAtTransform(transform, new Cesium.Cartesian3(-range * 0.9, range * 0.55, range * 0.45))
      else carry(camera, transform)
      return
    }
    if (k === null) {
      if (home) {
        camera.lookAtTransform(Cesium.Matrix4.IDENTITY)
        const distance = Math.max(HOME_DISTANCE_M, norm(fixed[ref]) * 1.8)
        camera.setView({ destination: asCartesian(scale(normalize(fixed[ref]), distance)) })
      }
      // A fresh frame keeps the camera where it is in the world; after that it moves with the frame.
      transform = frame === 'inertial' ? frameMatrix(ex, ey, ez, [0, 0, 0]) : Cesium.Matrix4.IDENTITY
      if (fresh) camera.lookAtTransform(transform)
      else if (frame === 'inertial') carry(camera, transform)
      return
    }
    const origin = fixed[k]
    if (frame === 'inertial') transform = frameMatrix(ex, ey, ez, origin)
    else transform = Cesium.Transforms.eastNorthUpToFixedFrame(asCartesian(origin))
    range = followRange(states, k)
    if (fresh) camera.lookAtTransform(transform, new Cesium.HeadingPitchRange(0, -0.45, range))
    else carry(camera, transform)
  }

  private pick(position: Cesium.Cartesian2): number | null {
    const picked = this.scene.pick(position) as { id?: Picked } | undefined
    return picked?.id?.kind === 'spacecraft' ? picked.id.index : null
  }

  // ---- Earth styles ----------------------------------------------------------------

  private applyStyle(): void {
    const scene = this.scene
    const style = this.options.style
    const globe = scene.globe
    globe.baseColor = style === 'dark' ? color('#05070b') : color('#0b1424')
    globe.enableLighting = style === 'natural'
    globe.showGroundAtmosphere = style === 'natural'
    globe.dynamicAtmosphereLighting = style === 'natural'
    if (style !== 'natural') scene.light = new Cesium.SunLight()
    const sky = scene.skyAtmosphere!
    sky.show = true
    sky.saturationShift = style === 'natural' ? 0 : -0.75
    sky.brightnessShift = style === 'natural' ? 0 : -0.55
    if (this.coast) {
      this.coast.show = style !== 'natural'
      this.setLineColor(this.coast, style === 'dark' ? color(LINE, 0.75) : color(LINE, 0.5))
    }
    if (this.graticule) {
      this.graticule.show = this.options.grid && style !== 'natural'
      this.setLineColor(this.graticule, color(LINE, style === 'dark' ? 0.13 : 0.1))
    }
    void this.setImagery(style)
    scene.requestRender()
  }

  private setLineColor(collection: Cesium.PolylineCollection, c: Cesium.Color): void {
    for (let i = 0; i < collection.length; i++) collection.get(i).material.uniforms.color = c
  }

  private async setImagery(style: EarthStyle): Promise<void> {
    const layers = this.scene.imageryLayers
    if (style === 'dark') {
      if (this.imagery) this.imagery.show = false
      return
    }
    if (!this.imagery) {
      this.imageryProvider ??= Cesium.TileMapServiceImageryProvider.fromUrl(
        Cesium.buildModuleUrl('Assets/Textures/NaturalEarthII'),
      )
      const provider = await this.imageryProvider
      if (this.destroyed || this.imagery) return
      this.imagery = layers.addImageryProvider(provider)
    }
    const muted = this.options.style === 'muted'
    this.imagery.show = this.options.style !== 'dark'
    this.imagery.saturation = muted ? 0.12 : 1
    this.imagery.brightness = muted ? 0.5 : 1
    this.imagery.contrast = muted ? 1.25 : 1
    this.scene.requestRender()
  }

  /** Lines just above the ellipsoid, high enough that no chord dips under it. */
  private groundLines(lines: number[][][], c: Cesium.Color, width: number): Cesium.PolylineCollection {
    const collection = new Cesium.PolylineCollection()
    for (const line of lines.flatMap(splitAtSeams)) {
      collection.add({
        positions: Cesium.Cartesian3.fromDegreesArrayHeights(densify(line).flatMap(([lon, lat]) => [lon, lat, LINE_HEIGHT_M])),
        width,
        material: Cesium.Material.fromType('Color', { color: c }),
      })
    }
    return this.scene.primitives.add(collection)
  }

  private buildCoastlines(): void {
    // Every arc once: coastlines and the borders between countries.
    const topology = countries as unknown as Topology<{ countries: GeometryCollection }>
    this.coast = this.groundLines(mesh(topology, topology.objects.countries).coordinates, color(LINE, 0.75), 1)
  }

  private buildGraticule(): void {
    const lines: number[][][] = []
    for (let lon = -180; lon < 180; lon += 15) {
      const line: number[][] = []
      for (let lat = -80; lat <= 80; lat += 1) line.push([lon, lat])
      lines.push(line)
    }
    for (let lat = -75; lat <= 75; lat += 15) {
      const line: number[][] = []
      for (let lon = -180; lon <= 180; lon += 1) line.push([lon, lat])
      lines.push(line)
    }
    this.graticule = this.groundLines(lines, color(LINE, 0.13), 1)
  }
}

const add3 = (a: Vec3, b: Vec3): Vec3 => [a[0] + b[0], a[1] + b[1], a[2] + b[2]]

/** Distance from Earth's centre that shows the whole globe; higher orbits move it out. */
const HOME_DISTANCE_M = 2.6e7

/** A 1° chord sags 0.25 km below the ellipsoid; lines sit above that. */
const LINE_HEIGHT_M = 1000

/** A camera distance that frames the shown spacecraft around the RIC reference. */
function formationRange(states: ReturnType<Track['state']>[], ref: number, shown: (k: number) => boolean): number {
  const spread = Math.max(0, ...states.filter((_, k) => shown(k)).map((s) => norm(sub(s.r, states[ref].r))))
  return Math.min(Math.max(spread * 3, 60), 4e6)
}

/** A camera distance for following one spacecraft: its nearest neighbour in view, or 1500 km. */
function followRange(states: ReturnType<Track['state']>[], k: number): number {
  const others = states.filter((_, j) => j !== k).map((s) => norm(sub(s.r, states[k].r)))
  if (!others.length) return 1.5e6
  return Math.min(Math.max(Math.min(...others) * 4, 200), 2e6)
}

/** Move the camera into `transform` keeping its pose relative to the frame, not the world. */
function carry(camera: Cesium.Camera, transform: Cesium.Matrix4): void {
  const position = camera.position.clone()
  const direction = camera.direction.clone()
  const up = camera.up.clone()
  const right = camera.right.clone()
  camera.lookAtTransform(transform)
  camera.position = position
  camera.direction = direction
  camera.up = up
  camera.right = right
}
