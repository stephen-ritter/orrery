<script setup lang="ts">
/**
 * A model drawn as scryer draws it: the OBJ mirrored through y = 0, in body axes, with its
 * bounding box, and metal-roughness materials shaded as PBR. Files come through the API with
 * the caller's token, as blob URLs.
 */
import * as THREE from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import { MTLLoader } from 'three/addons/loaders/MTLLoader.js'
import { OBJLoader } from 'three/addons/loaders/OBJLoader.js'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api } from '@/api/client'
import type { ModelEntry } from '@/api/types'

const props = withDefaults(defineProps<{ model: ModelEntry | null; height?: string }>(), { height: '320px' })

const host = ref<HTMLDivElement | null>(null)
const status = ref<string | null>(null)

const AXIS_COLORS = ['#ef4444', '#22c55e', '#3b82f6']
let renderer: THREE.WebGLRenderer | null = null
let controls: OrbitControls | null = null
let resize: ResizeObserver | null = null
let frame = 0
let urls: string[] = []
let token = 0
const scene = new THREE.Scene()
const camera = new THREE.PerspectiveCamera(40, 1, 0.01, 1e5)
const content = new THREE.Group()
scene.add(content)
scene.add(new THREE.AmbientLight(0xffffff, 0.6))
const sun = new THREE.DirectionalLight(0xffffff, 2.2)
sun.position.set(3, 2, 4)
scene.add(sun)

function clear(): void {
  for (const child of [...content.children]) {
    content.remove(child)
    child.traverse((node) => {
      const mesh = node as THREE.Mesh
      mesh.geometry?.dispose()
      const materials = Array.isArray(mesh.material) ? mesh.material : mesh.material ? [mesh.material] : []
      for (const m of materials) {
        const maps = m as THREE.MeshStandardMaterial
        for (const map of [maps.map, maps.normalMap, maps.roughnessMap, maps.metalnessMap, maps.emissiveMap]) {
          map?.dispose()
        }
        m.dispose()
      }
    })
  }
  for (const url of urls) URL.revokeObjectURL(url)
  urls = []
}

/** A material's MTL terms, keyed by lower-case directive, as MTLLoader keeps them. */
type MtlInfo = Record<string, string | number[] | undefined>

/** `phong` as a PBR material when its MTL declares metal or roughness, as scryer shades it. */
function pbr(phong: THREE.MeshPhongMaterial, info: MtlInfo | undefined, textures: THREE.TextureLoader): THREE.Material {
  if (!info || !['pr', 'pm', 'map_pr', 'map_pm'].some((key) => key in info)) return phong
  const factor = (key: string, fallback: number) => {
    const value = Number(Array.isArray(info[key]) ? (info[key] as number[])[0] : info[key])
    return Number.isFinite(value) ? value : fallback
  }
  const map = (key: string) => {
    const file = info[key]
    return typeof file === 'string' ? textures.load(file.split(/\s+/).pop() ?? file) : null
  }
  // three.js reads roughness from green and metalness from blue, as glTF packs them.
  const standard = new THREE.MeshStandardMaterial({
    name: phong.name,
    color: phong.color,
    map: phong.map,
    normalMap: phong.normalMap,
    emissive: phong.emissive,
    emissiveMap: phong.emissiveMap,
    roughness: factor('pr', 1),
    metalness: factor('pm', 'map_pm' in info ? 1 : 0),
    roughnessMap: map('map_pr'),
    metalnessMap: map('map_pm'),
  })
  phong.dispose()
  return standard
}

/** Body axes from the origin, each as long as the model is wide. */
function axes(length: number): THREE.Group {
  const group = new THREE.Group()
  const directions = [new THREE.Vector3(1, 0, 0), new THREE.Vector3(0, 1, 0), new THREE.Vector3(0, 0, 1)]
  directions.forEach((dir, i) => {
    group.add(new THREE.ArrowHelper(dir, new THREE.Vector3(), length, AXIS_COLORS[i], length * 0.08, length * 0.04))
  })
  return group
}

async function load(model: ModelEntry | null): Promise<void> {
  const mine = ++token
  clear()
  const files = Object.keys(model?.summary.files ?? {})
  const obj = model?.summary.obj
  if (!model || !obj) {
    status.value = model ? `${model.name} is drawn by scryer itself; there is no file to preview` : 'No model'
    return
  }
  status.value = 'Loading…'
  try {
    const blobs = new Map<string, string>()
    const texts = new Map<string, string>()
    // The glTF a set was converted from is kept beside it but not drawn.
    for (const file of files.filter((f) => !/\.(glb|gltf|bin)$/i.test(f))) {
      const blob = await api.modelFile(model.name, file)
      if (/\.(obj|mtl)$/i.test(file)) texts.set(file, await blob.text())
      else {
        const url = URL.createObjectURL(blob)
        urls.push(url)
        blobs.set(file, url)
      }
    }
    if (mine !== token) return
    const manager = new THREE.LoadingManager()
    manager.setURLModifier((url) => blobs.get(url.split('/').pop() ?? url) ?? url)
    const loader = new OBJLoader(manager)
    const objText = texts.get(obj) ?? ''
    const library = /^mtllib\s+(\S+)/m.exec(objText)?.[1]
    let infos: Record<string, MtlInfo> = {}
    if (library && texts.has(library)) {
      const materials = new MTLLoader(manager).parse(texts.get(library)!, '')
      materials.preload()
      loader.setMaterials(materials)
      infos = materials.materialsInfo as Record<string, MtlInfo>
    }
    const mesh = loader.parse(objText)
    const textures = new THREE.TextureLoader(manager)
    mesh.traverse((node) => {
      const part = node as THREE.Mesh
      if (!part.material) return
      const shade = (m: THREE.Material) => {
        const out = m instanceof THREE.MeshPhongMaterial ? pbr(m, infos[m.name], textures) : m
        out.side = THREE.DoubleSide
        return out
      }
      part.material = Array.isArray(part.material) ? part.material.map(shade) : shade(part.material)
    })
    // scryer mirrors each OBJ through y = 0 into body axes.
    mesh.scale.set(1, -1, 1)
    const box = new THREE.Box3().setFromObject(mesh)
    const size = box.getSize(new THREE.Vector3())
    const width = Math.max(size.x, size.y, size.z, 1e-3)
    content.add(mesh, new THREE.Box3Helper(box, 0x94a3b8), axes(width * 0.75))
    const centre = box.getCenter(new THREE.Vector3())
    camera.position.copy(centre).add(new THREE.Vector3(1.4, -1.1, 0.9).multiplyScalar(width * 1.3))
    camera.up.set(0, 0, 1)
    camera.near = width / 1000
    camera.far = width * 100
    camera.updateProjectionMatrix()
    controls?.target.copy(centre)
    controls?.update()
    status.value = null
  } catch (err) {
    if (mine === token) status.value = `Could not draw ${model.name}: ${err instanceof Error ? err.message : err}`
  }
}

function fit(): void {
  if (!renderer || !host.value) return
  const { clientWidth: w, clientHeight: h } = host.value
  renderer.setSize(w, h, false)
  camera.aspect = w / Math.max(h, 1)
  camera.updateProjectionMatrix()
}

onMounted(() => {
  if (!host.value) return
  try {
    renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true })
  } catch {
    status.value = 'This browser cannot draw WebGL'
    return
  }
  renderer.setPixelRatio(window.devicePixelRatio)
  host.value.prepend(renderer.domElement)
  controls = new OrbitControls(camera, renderer.domElement)
  resize = new ResizeObserver(fit)
  resize.observe(host.value)
  fit()
  const tick = (): void => {
    frame = requestAnimationFrame(tick)
    controls?.update()
    renderer?.render(scene, camera)
  }
  tick()
  void load(props.model)
})

watch(
  () => [props.model?.name, props.model?.sha256],
  () => void load(props.model),
)

onBeforeUnmount(() => {
  token++
  cancelAnimationFrame(frame)
  resize?.disconnect()
  controls?.dispose()
  clear()
  renderer?.dispose()
})
</script>

<template>
  <div ref="host" class="preview" :style="{ height }">
    <p v-if="status" class="status faint">{{ status }}</p>
    <p class="legend">
      <span class="x">X</span> <span class="y">Y</span> <span class="z">Z</span> body axes · box is the model's extent
    </p>
  </div>
</template>

<style scoped>
.preview {
  position: relative;
  border: 1px solid var(--border);
  border-radius: var(--radius, 8px);
  background: #05070b;
  overflow: hidden;
}
.preview :deep(canvas) {
  display: block;
  width: 100%;
  height: 100%;
}
.status {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  margin: 0;
  padding: var(--space-4);
  text-align: center;
}
.legend {
  font-size: 11px;
  position: absolute;
  left: 8px;
  bottom: 6px;
  margin: 0;
  color: #94a3b8;
  pointer-events: none;
}
.x {
  color: #ef4444;
}
.y {
  color: #22c55e;
}
.z {
  color: #3b82f6;
}
</style>
