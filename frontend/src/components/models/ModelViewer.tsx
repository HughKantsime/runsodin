import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import { useState, useEffect, useRef, useCallback } from 'react'
import { X, RotateCcw, ZoomIn, ZoomOut, Maximize2, Box } from 'lucide-react'
import { fetchAPI } from '../../api'
import * as THREE from 'three'

/**
 * 3D Model Viewer using Three.js
 * Renders mesh geometry extracted from .3mf files
 * Opens as a modal overlay from model cards
 */

export default function ModelViewer({ modelId, fileId, modelName, onClose }: { modelId?: number; fileId?: number; modelName?: string; onClose: () => void }) {
  const { t, formatLocale } = useTranslation()
  const containerRef = useRef(null)
  const rendererRef = useRef(null)
  const sceneRef = useRef(null)
  const cameraRef = useRef(null)
  const controlsRef = useRef(null)
  const frameRef = useRef(null)
  const meshRef = useRef(null)
  
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [meshInfo, setMeshInfo] = useState(null)
  const [wireframe, setWireframe] = useState(false)

  // Cleanup on unmount
  useEffect(() => {
    return () => {
      if (frameRef.current) cancelAnimationFrame(frameRef.current)
      if (rendererRef.current) {
        rendererRef.current.dispose()
        rendererRef.current.forceContextLoss()
      }
      if (controlsRef.current) controlsRef.current.dispose()
    }
  }, [])

  // Simple orbit controls (no import needed)
  const setupControls = useCallback((camera, domElement) => {
    let isDown = false
    let isRightDown = false
    let prevX = 0, prevY = 0
    let theta = Math.PI / 4, phi = Math.PI / 3
    const initialRadius = camera.position.length()
    let radius = initialRadius
    const target = new THREE.Vector3(0, 0, 0)
    
    const updateCamera = () => {
      camera.position.x = target.x + radius * Math.sin(phi) * Math.cos(theta)
      camera.position.y = target.y + radius * Math.cos(phi)
      camera.position.z = target.z + radius * Math.sin(phi) * Math.sin(theta)
      camera.lookAt(target)
    }
    
    const onMouseDown = (e) => {
      if (e.button === 0) { isDown = true }
      if (e.button === 2) { isRightDown = true }
      prevX = e.clientX
      prevY = e.clientY
    }
    
    const onMouseUp = () => { isDown = false; isRightDown = false }
    
    const onMouseMove = (e) => {
      const dx = e.clientX - prevX
      const dy = e.clientY - prevY
      prevX = e.clientX
      prevY = e.clientY
      
      if (isDown) {
        // Rotate
        theta -= dx * 0.01
        phi -= dy * 0.01
        phi = Math.max(0.1, Math.min(Math.PI - 0.1, phi))
        updateCamera()
      }
      if (isRightDown) {
        // Pan
        const panSpeed = radius * 0.002
        const right = new THREE.Vector3()
        const up = new THREE.Vector3()
        camera.getWorldDirection(new THREE.Vector3())
        right.crossVectors(camera.up, new THREE.Vector3().subVectors(camera.position, target)).normalize()
        up.copy(camera.up)
        target.add(right.multiplyScalar(dx * panSpeed))
        target.add(up.multiplyScalar(-dy * panSpeed))
        updateCamera()
      }
    }
    
    const onWheel = (e) => {
      e.preventDefault()
      radius *= e.deltaY > 0 ? 1.1 : 0.9
      radius = Math.max(1, Math.min(1000, radius))
      updateCamera()
    }
    
    domElement.addEventListener('mousedown', onMouseDown)
    domElement.addEventListener('mouseup', onMouseUp)
    domElement.addEventListener('mousemove', onMouseMove)
    domElement.addEventListener('wheel', onWheel, { passive: false })
    domElement.addEventListener('contextmenu', (e) => e.preventDefault())
    
    // Touch support
    let lastTouchDist = 0
    const onTouchStart = (e) => {
      if (e.touches.length === 1) {
        isDown = true
        prevX = e.touches[0].clientX
        prevY = e.touches[0].clientY
      } else if (e.touches.length === 2) {
        lastTouchDist = Math.hypot(
          e.touches[0].clientX - e.touches[1].clientX,
          e.touches[0].clientY - e.touches[1].clientY
        )
      }
    }
    const onTouchMove = (e) => {
      e.preventDefault()
      if (e.touches.length === 1 && isDown) {
        const dx = e.touches[0].clientX - prevX
        const dy = e.touches[0].clientY - prevY
        prevX = e.touches[0].clientX
        prevY = e.touches[0].clientY
        theta -= dx * 0.01
        phi -= dy * 0.01
        phi = Math.max(0.1, Math.min(Math.PI - 0.1, phi))
        updateCamera()
      } else if (e.touches.length === 2) {
        const dist = Math.hypot(
          e.touches[0].clientX - e.touches[1].clientX,
          e.touches[0].clientY - e.touches[1].clientY
        )
        radius *= lastTouchDist / dist
        radius = Math.max(1, Math.min(1000, radius))
        lastTouchDist = dist
        updateCamera()
      }
    }
    const onTouchEnd = () => { isDown = false }
    
    domElement.addEventListener('touchstart', onTouchStart, { passive: false })
    domElement.addEventListener('touchmove', onTouchMove, { passive: false })
    domElement.addEventListener('touchend', onTouchEnd)
    
    updateCamera()
    
    return {
      dispose: () => {
        domElement.removeEventListener('mousedown', onMouseDown)
        domElement.removeEventListener('mouseup', onMouseUp)
        domElement.removeEventListener('mousemove', onMouseMove)
        domElement.removeEventListener('wheel', onWheel)
        domElement.removeEventListener('touchstart', onTouchStart)
        domElement.removeEventListener('touchmove', onTouchMove)
        domElement.removeEventListener('touchend', onTouchEnd)
      },
      reset: () => {
        theta = Math.PI / 4
        phi = Math.PI / 3
        radius = initialRadius
        target.set(0, 0, 0)
        updateCamera()
      },
      zoomIn: () => { radius *= 0.8; updateCamera() },
      zoomOut: () => { radius *= 1.25; updateCamera() }
    }
  }, [])

  // Initialize scene and load mesh
  useEffect(() => {
    if (!containerRef.current || (!modelId && !fileId)) return

    let cancelled = false

    async function init() {
      try {
        // Fetch mesh data — prefer fileId (direct print file), fall back to modelId
        const meshUrl = fileId
          ? `/print-files/${fileId}/mesh`
          : `/models/${modelId}/mesh`
        const meshData = await fetchAPI<{
          vertices: number[]; triangles: number[]; vertex_count: number; triangle_count: number
        }>(meshUrl)
        if (cancelled) return
        
        if (!meshData || !meshData.vertices || !meshData.triangles) {
          setLoading(false)
          return
        }
        
        setMeshInfo({
          vertices: meshData.vertex_count,
          triangles: meshData.triangle_count
        })
        
        const container = containerRef.current
        const width = container.clientWidth
        const height = container.clientHeight
        
        // Scene
        const scene = new THREE.Scene()
        scene.background = new THREE.Color(0x1a1a2e)
        sceneRef.current = scene
        
        // Camera
        const camera = new THREE.PerspectiveCamera(45, width / height, 0.1, 10000)
        cameraRef.current = camera
        
        // Renderer
        const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true })
        renderer.setSize(width, height)
        renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2))
        renderer.shadowMap.enabled = true
        container.appendChild(renderer.domElement)
        rendererRef.current = renderer
        
        // Build geometry from mesh data
        const geometry = new THREE.BufferGeometry()
        const vertices = new Float32Array(meshData.vertices)
        const indices = new Uint32Array(meshData.triangles)
        
        geometry.setAttribute('position', new THREE.BufferAttribute(vertices, 3))
        geometry.setIndex(new THREE.BufferAttribute(indices, 1))
        geometry.computeVertexNormals()
        
        // Center and scale the model
        geometry.computeBoundingBox()
        const box = geometry.boundingBox
        const center = new THREE.Vector3()
        box.getCenter(center)
        geometry.translate(-center.x, -center.y, -center.z)
        
        const size = new THREE.Vector3()
        box.getSize(size)
        const maxDim = Math.max(size.x, size.y, size.z)
        const scale = 100 / maxDim  // normalize to ~100 units
        geometry.scale(scale, scale, scale)
        
        // Material — industrial look matching O.D.I.N. theme
        const material = new THREE.MeshPhongMaterial({
          color: 0xd4a843,       // amber/gold — matches O.D.I.N. accent
          specular: 0x444444,
          shininess: 30,
          flatShading: false,
          side: THREE.DoubleSide
        })
        
        const mesh = new THREE.Mesh(geometry, material)
        mesh.castShadow = true
        mesh.receiveShadow = true
        scene.add(mesh)
        meshRef.current = mesh
        
        // Grid floor
        const gridHelper = new THREE.GridHelper(200, 20, 0x333355, 0x222244)
        gridHelper.position.y = -size.y * scale / 2
        scene.add(gridHelper)
        
        // Lighting
        const ambientLight = new THREE.AmbientLight(0x404060, 0.6)
        scene.add(ambientLight)
        
        const dirLight = new THREE.DirectionalLight(0xffffff, 0.8)
        dirLight.position.set(100, 150, 100)
        dirLight.castShadow = true
        scene.add(dirLight)
        
        const dirLight2 = new THREE.DirectionalLight(0x8888ff, 0.3)
        dirLight2.position.set(-100, 50, -100)
        scene.add(dirLight2)
        
        const rimLight = new THREE.DirectionalLight(0xd4a843, 0.2)
        rimLight.position.set(0, -50, -100)
        scene.add(rimLight)
        
        // Position camera
        camera.position.set(80, 60, 80)
        camera.lookAt(0, 0, 0)
        
        // Controls
        const controls = setupControls(camera, renderer.domElement)
        controlsRef.current = controls
        
        // Animation loop
        const animate = () => {
          frameRef.current = requestAnimationFrame(animate)
          renderer.render(scene, camera)
        }
        animate()
        
        // Handle resize
        const onResize = () => {
          const w = container.clientWidth
          const h = container.clientHeight
          camera.aspect = w / h
          camera.updateProjectionMatrix()
          renderer.setSize(w, h)
        }
        window.addEventListener('resize', onResize)
        
        setLoading(false)
        
      } catch (err: any) {
        if (cancelled) return
        if (err.status !== 404) {
          console.error('3D viewer error:', err)
          setError(requestMessage(err, t) || t('library.failed_to_load_3d_model'))
        }
        setLoading(false)
      }
    }
    
    init()
    
    return () => { cancelled = true }
  }, [modelId, fileId, setupControls])

  // Toggle wireframe
  useEffect(() => {
    if (meshRef.current) {
      meshRef.current.material.wireframe = wireframe
    }
  }, [wireframe])

  // Close on Escape
  useEffect(() => {
    const handleKey = (e) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', handleKey)
    return () => window.removeEventListener('keydown', handleKey)
  }, [onClose])

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-sm" role="dialog" aria-modal="true" aria-labelledby="model-viewer-title">
      <div className="relative w-[90vw] h-[80vh] max-w-6xl bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] overflow-hidden flex flex-col">

        {/* Header */}
        <div className="flex items-center justify-between px-4 py-3 border-b border-[var(--brand-card-border)] bg-[var(--brand-card-bg)]/80">
          <div className="flex items-center gap-3">
            <Box size={18} className="text-amber-400" aria-hidden="true" />
            <h3 id="model-viewer-title" className="font-medium text-white">{modelName || t('library.3d_preview')}</h3>
            {meshInfo && (
              <span className="text-xs text-[var(--brand-muted)]">
                {t('library.count_vertices', { count: meshInfo.vertices, number: meshInfo.vertices.toLocaleString(formatLocale) })} · {t('library.count_triangles', { count: meshInfo.triangles, number: meshInfo.triangles.toLocaleString(formatLocale) })}
              </span>
            )}
          </div>
          <div className="flex items-center gap-2">
            {/* Wireframe toggle */}
            <button
              onClick={() => setWireframe(!wireframe)}
              className={`px-2 py-1 text-xs rounded-md ${wireframe ? 'bg-amber-500/20 text-amber-400 border border-amber-500/30' : 'bg-transparent text-[var(--brand-text-secondary)] border border-[var(--brand-card-border)]'}`}
              title={t('library.toggle_wireframe')}
            >
              {t('library.wireframe')}
            </button>
            {/* Zoom controls */}
            <button
              onClick={() => controlsRef.current?.zoomIn()}
              className="p-1.5 bg-transparent hover:bg-white/10 rounded-md text-[var(--brand-text-secondary)]"
              aria-label={t('planner.zoom_in')}
            >
              <ZoomIn size={14} />
            </button>
            <button
              onClick={() => controlsRef.current?.zoomOut()}
              className="p-1.5 bg-transparent hover:bg-white/10 rounded-md text-[var(--brand-text-secondary)]"
              aria-label={t('planner.zoom_out')}
            >
              <ZoomOut size={14} />
            </button>
            {/* Reset view */}
            <button
              onClick={() => controlsRef.current?.reset()}
              className="p-1.5 bg-transparent hover:bg-white/10 rounded-md text-[var(--brand-text-secondary)]"
              aria-label={t('library.reset_view')}
            >
              <RotateCcw size={14} />
            </button>
            {/* Close */}
            <button
              onClick={onClose}
              className="p-1.5 bg-transparent hover:bg-red-600 rounded-md text-[var(--brand-text-secondary)]"
              aria-label={t('library.close_3d_preview')}
            >
              <X size={14} />
            </button>
          </div>
        </div>
        
        {/* Viewer area */}
        <div ref={containerRef} className="flex-1 relative cursor-grab active:cursor-grabbing bg-black">
          {loading && (
            <div className="absolute inset-0 flex items-center justify-center">
              <div className="text-center">
                <div className="animate-spin w-8 h-8 border-2 border-amber-400 border-t-transparent rounded-full mx-auto mb-3" />
                <p className="text-[var(--brand-muted)] text-sm">{t('library.loading_3d_model')}</p>
              </div>
            </div>
          )}
          {!loading && (error || !meshInfo) && (
            <div className="absolute inset-0 flex items-center justify-center">
              <div className="text-center">
                <Box size={48} className="text-[var(--brand-muted)] mx-auto mb-3" />
                <p className="text-[var(--brand-muted)] text-sm">{error || t('library.no_3d_preview_available')}</p>
              </div>
            </div>
          )}
        </div>
        
        {/* Footer hint */}
        <div className="px-4 py-2 border-t border-[var(--brand-card-border)] bg-[var(--brand-card-bg)]/80">
          <p className="text-xs text-[var(--brand-muted)]">
            {t('library.left_click_drag_to_rotate_right')}
          </p>
        </div>
      </div>
    </div>
  )
}
