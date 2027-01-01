"""Project scaffolding, bug fixing, browser opening, skill management, and banner helpers for ``research.shell``."""

from __future__ import annotations

import contextlib
import io
import logging
import os
import re
import sys
import webbrowser
from collections.abc import Callable
from pathlib import Path

from research._shell_pkg.dispatch import execute_subcommand
from research._shell_pkg.project_ops import (
    _collect_sibling_project_context,
    _has_truncation_stub_marker,
    _is_ollama_offline_text,
    _preflight_ollama_interactive,
    _repair_code_syntax,
    _verify_generated_syntax,
    get_active_project_dir,
    resolve_target_dir,
    resolve_target_file,
    set_active_project_dir,
)
from research._shell_pkg.terminal import (
    CaptureStream,
    ThinkingSpinner,
    _active_model_override,
)

_diagnostic_log = logging.getLogger(__name__)


def create_project_scaffold(
    target_dir_str: str,
    project_type_or_prompt: str = "",
    stream=sys.stdout,
) -> tuple[bool, str, list[str]]:
    """
    Creates a new project directory and scaffolds initial files based on type or instructions.
    Supports web (HTML/CSS/JS), Python, and custom project scaffolding.
    Returns (success, message, created_files).
    """
    clean_target = target_dir_str.strip().strip('"').strip("'")
    target_path = resolve_target_dir(clean_target)
    try:
        target_path.mkdir(parents=True, exist_ok=True)
        set_active_project_dir(target_path)
    except Exception as e:
        return False, f"Error creating directory '{target_path}': {e}", []

    prompt_lower = (project_type_or_prompt or "").lower()
    created_files: list[str] = []

    is_drone_game = any(
        k in prompt_lower
        for k in ("drone", "dron", "shooting", "military", "flight", "turret")
    )
    is_threejs = (
        any(
            k in prompt_lower
            for k in ("three", "threejs", "treejs", "tree.js", "3d", "webgl")
        )
        or is_drone_game
    )

    # 1. Web / HTML / Game project
    if (
        any(
            k in prompt_lower
            for k in (
                "web",
                "html",
                "game",
                "threejs",
                "frontend",
                "canvas",
                "css",
                "js",
            )
        )
        or not prompt_lower
        or is_threejs
    ):
        index_html = target_path / "index.html"
        style_css = target_path / "style.css"
        script_js = target_path / "script.js"
        readme_md = target_path / "README.md"

        title = target_path.name.replace("_", " ").replace("-", " ").title()
        if not index_html.exists():
            if is_drone_game:
                html_body = (
                    f'<!DOCTYPE html>\n<html lang="en">\n<head>\n'
                    f'  <meta charset="UTF-8">\n'
                    f'  <meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
                    f"  <title>{title} - Realistic Military Drone Shooter 3D</title>\n"
                    f'  <link rel="stylesheet" href="style.css">\n'
                    f'  <script src="https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"></script>\n'
                    f"</head>\n<body>\n"
                    f'  <div id="hud">\n'
                    f'    <div class="hud-bar top-bar">\n'
                    f'      <div class="hud-panel"><span class="label">UAV:</span> <strong>MQ-9 REAPER [ACTIVE]</strong></div>\n'
                    f'      <div class="hud-panel"><span class="label">TARGETS:</span> <span id="scoreVal">0</span> / 8</div>\n'
                    f'      <div class="hud-panel"><span class="label">ALT:</span> <span id="altVal">45</span>m | <span class="label">SPD:</span> <span id="spdVal">0</span> km/h</div>\n'
                    f"    </div>\n"
                    f'    <div id="crosshair"><div class="reticle"></div></div>\n'
                    f'    <div class="hud-bar bottom-bar">\n'
                    f'      <div class="hud-panel"><span class="label">HULL:</span> <span id="hpVal">100%</span></div>\n'
                    f'      <div class="hud-panel"><span class="label">AMMO:</span> <span id="ammoVal">500</span> [SPACE TO FIRE]</div>\n'
                    f'      <div class="hud-panel controls-hint">W/S: Pitch/Thrust | A/D: Turn | SPACE: Shoot | SHIFT: Boost | R: Reset</div>\n'
                    f"    </div>\n"
                    f"  </div>\n"
                    f'  <script src="script.js"></script>\n'
                    f"</body>\n</html>\n"
                )
            elif is_threejs:
                html_body = (
                    f'<!DOCTYPE html>\n<html lang="en">\n<head>\n'
                    f'  <meta charset="UTF-8">\n'
                    f'  <meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
                    f"  <title>{title} (3D Three.js)</title>\n"
                    f'  <link rel="stylesheet" href="style.css">\n'
                    f'  <script src="https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"></script>\n'
                    f"</head>\n<body>\n"
                    f'  <div id="overlay" style="position:absolute;top:16px;left:16px;color:#00ff88;font-family:sans-serif;z-index:10;text-shadow:0 0 8px rgba(0,255,136,0.5);">\n'
                    f'    <h1 style="margin:0;">{title}</h1>\n'
                    f'    <p style="margin:4px 0 0;">3D Web Game powered by Three.js</p>\n'
                    f"  </div>\n"
                    f'  <script src="script.js"></script>\n'
                    f"</body>\n</html>\n"
                )
            else:
                html_body = (
                    f'<!DOCTYPE html>\n<html lang="en">\n<head>\n'
                    f'  <meta charset="UTF-8">\n'
                    f'  <meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
                    f"  <title>{title}</title>\n"
                    f'  <link rel="stylesheet" href="style.css">\n'
                    f"</head>\n<body>\n"
                    f'  <div id="app">\n'
                    f"    <h1>{title}</h1>\n"
                    f'    <canvas id="mainCanvas"></canvas>\n'
                    f"  </div>\n"
                    f'  <script src="script.js"></script>\n'
                    f"</body>\n</html>\n"
                )
            index_html.write_text(html_body, encoding="utf-8")
            created_files.append("index.html")

        if not style_css.exists():
            if is_drone_game:
                css_body = (
                    "body {\n"
                    "  margin: 0;\n"
                    "  padding: 0;\n"
                    "  overflow: hidden;\n"
                    "  background: #050a14;\n"
                    "  font-family: 'Courier New', Courier, monospace;\n"
                    "  color: #00ff88;\n"
                    "  user-select: none;\n"
                    "}\n"
                    "canvas {\n"
                    "  display: block;\n"
                    "  width: 100vw;\n"
                    "  height: 100vh;\n"
                    "}\n"
                    "#hud {\n"
                    "  position: absolute;\n"
                    "  top: 0; left: 0; width: 100%; height: 100%;\n"
                    "  pointer-events: none;\n"
                    "  display: flex;\n"
                    "  flex-direction: column;\n"
                    "  justify-content: space-between;\n"
                    "  box-sizing: border-box;\n"
                    "  padding: 16px 20px;\n"
                    "}\n"
                    ".hud-bar {\n"
                    "  display: flex;\n"
                    "  justify-content: space-between;\n"
                    "  align-items: center;\n"
                    "}\n"
                    ".hud-panel {\n"
                    "  background: rgba(5, 18, 30, 0.85);\n"
                    "  border: 1px solid #00ff88;\n"
                    "  box-shadow: 0 0 10px rgba(0, 255, 136, 0.3);\n"
                    "  padding: 6px 14px;\n"
                    "  border-radius: 4px;\n"
                    "  font-size: 13px;\n"
                    "  font-weight: bold;\n"
                    "  letter-spacing: 1px;\n"
                    "  text-shadow: 0 0 6px rgba(0, 255, 136, 0.8);\n"
                    "}\n"
                    ".hud-panel .label {\n"
                    "  color: #77bbaa;\n"
                    "  font-size: 11px;\n"
                    "}\n"
                    ".controls-hint {\n"
                    "  font-size: 12px;\n"
                    "  color: #aaffdd;\n"
                    "}\n"
                    "#crosshair {\n"
                    "  position: absolute;\n"
                    "  top: 50%; left: 50%;\n"
                    "  transform: translate(-50%, -50%);\n"
                    "  width: 40px; height: 40px;\n"
                    "}\n"
                    ".reticle {\n"
                    "  position: relative;\n"
                    "  width: 100%; height: 100%;\n"
                    "  border: 2px solid rgba(0, 255, 136, 0.8);\n"
                    "  border-radius: 50%;\n"
                    "  box-shadow: 0 0 8px #00ff88;\n"
                    "}\n"
                    ".reticle::before {\n"
                    "  content: '';\n"
                    "  position: absolute;\n"
                    "  top: 19px; left: -10px; width: 60px; height: 2px;\n"
                    "  background: rgba(0, 255, 136, 0.8);\n"
                    "}\n"
                    ".reticle::after {\n"
                    "  content: '';\n"
                    "  position: absolute;\n"
                    "  top: -10px; left: 19px; width: 2px; height: 60px;\n"
                    "  background: rgba(0, 255, 136, 0.8);\n"
                    "}\n"
                )
            elif is_threejs:
                css_body = (
                    "body {\n"
                    "  margin: 0;\n"
                    "  padding: 0;\n"
                    "  overflow: hidden;\n"
                    "  background: #0d0d1a;\n"
                    "}\n"
                    "canvas {\n"
                    "  display: block;\n"
                    "  width: 100vw;\n"
                    "  height: 100vh;\n"
                    "}\n"
                )
            else:
                css_body = (
                    "body {\n"
                    "  margin: 0;\n"
                    "  padding: 0;\n"
                    "  background: #111;\n"
                    "  color: #fff;\n"
                    "  font-family: sans-serif;\n"
                    "  display: flex;\n"
                    "  justify-content: center;\n"
                    "  align-items: center;\n"
                    "  min-height: 100vh;\n"
                    "}\n"
                    "#app {\n"
                    "  text-align: center;\n"
                    "}\n"
                    "canvas {\n"
                    "  border: 1px solid #333;\n"
                    "  border-radius: 8px;\n"
                    "  background: #000;\n"
                    "}\n"
                )
            style_css.write_text(css_body, encoding="utf-8")
            created_files.append("style.css")

        if not script_js.exists():
            if is_drone_game:
                js_content = (
                    f"// {title} - Realistic Military Drone Shooter 3D (Three.js)\n"
                    "window.addEventListener('DOMContentLoaded', () => {\n"
                    "  if (typeof THREE === 'undefined') {\n"
                    "    console.error('Three.js CDN not available');\n"
                    "    return;\n"
                    "  }\n\n"
                    "  // 1. Audio System (Procedural Web Audio API)\n"
                    "  let audioCtx = null;\n"
                    "  function initAudio() {\n"
                    "    if (!audioCtx) {\n"
                    "      audioCtx = new (window.AudioContext || window.webkitAudioContext)();\n"
                    "    }\n"
                    "  }\n"
                    "  function playLaser() {\n"
                    "    if (!audioCtx) return;\n"
                    "    const osc = audioCtx.createOscillator();\n"
                    "    const gain = audioCtx.createGain();\n"
                    "    osc.type = 'sawtooth';\n"
                    "    osc.frequency.setValueAtTime(880, audioCtx.currentTime);\n"
                    "    osc.frequency.exponentialRampToValueAtTime(110, audioCtx.currentTime + 0.12);\n"
                    "    gain.gain.setValueAtTime(0.2, audioCtx.currentTime);\n"
                    "    gain.gain.exponentialRampToValueAtTime(0.01, audioCtx.currentTime + 0.12);\n"
                    "    osc.connect(gain);\n"
                    "    gain.connect(audioCtx.destination);\n"
                    "    osc.start();\n"
                    "    osc.stop(audioCtx.currentTime + 0.13);\n"
                    "  }\n"
                    "  function playBoom() {\n"
                    "    if (!audioCtx) return;\n"
                    "    const bufSize = audioCtx.sampleRate * 0.4;\n"
                    "    const buffer = audioCtx.createBuffer(1, bufSize, audioCtx.sampleRate);\n"
                    "    const data = buffer.getChannelData(0);\n"
                    "    for (let i = 0; i < bufSize; i++) data[i] = Math.random() * 2 - 1;\n"
                    "    const noise = audioCtx.createBufferSource();\n"
                    "    noise.buffer = buffer;\n"
                    "    const filter = audioCtx.createBiquadFilter();\n"
                    "    filter.type = 'lowpass';\n"
                    "    filter.frequency.setValueAtTime(600, audioCtx.currentTime);\n"
                    "    filter.frequency.exponentialRampToValueAtTime(40, audioCtx.currentTime + 0.4);\n"
                    "    const gain = audioCtx.createGain();\n"
                    "    gain.gain.setValueAtTime(0.4, audioCtx.currentTime);\n"
                    "    gain.gain.exponentialRampToValueAtTime(0.01, audioCtx.currentTime + 0.4);\n"
                    "    noise.connect(filter);\n"
                    "    filter.connect(gain);\n"
                    "    gain.connect(audioCtx.destination);\n"
                    "    noise.start();\n"
                    "  }\n\n"
                    "  // 2. Scene, Camera, Lighting\n"
                    "  const scene = new THREE.Scene();\n"
                    "  scene.background = new THREE.Color(0x060c18);\n"
                    "  scene.fog = new THREE.FogExp2(0x060c18, 0.0035);\n"
                    "  const camera = new THREE.PerspectiveCamera(65, window.innerWidth / window.innerHeight, 0.1, 2000);\n"
                    "  const renderer = new THREE.WebGLRenderer({ antialias: true });\n"
                    "  renderer.setSize(window.innerWidth, window.innerHeight);\n"
                    "  renderer.setPixelRatio(window.devicePixelRatio);\n"
                    "  renderer.shadowMap.enabled = true;\n"
                    "  document.body.appendChild(renderer.domElement);\n\n"
                    "  const ambient = new THREE.AmbientLight(0x446688, 0.8);\n"
                    "  scene.add(ambient);\n"
                    "  const sun = new THREE.DirectionalLight(0xffffff, 1.2);\n"
                    "  sun.position.set(100, 200, 100);\n"
                    "  scene.add(sun);\n\n"
                    "  // 3. Ground & Environment\n"
                    "  const groundGeo = new THREE.PlaneGeometry(3000, 3000, 60, 60);\n"
                    "  const groundMat = new THREE.MeshStandardMaterial({ color: 0x0a141e, roughness: 0.8, metalness: 0.2 });\n"
                    "  const ground = new THREE.Mesh(groundGeo, groundMat);\n"
                    "  ground.rotation.x = -Math.PI / 2;\n"
                    "  scene.add(ground);\n"
                    "  const grid = new THREE.GridHelper(3000, 150, 0x00ff88, 0x112233);\n"
                    "  grid.position.y = 0.2;\n"
                    "  scene.add(grid);\n\n"
                    "  // Military bunkers and towers\n"
                    "  const buildingMat = new THREE.MeshStandardMaterial({ color: 0x1f2937, roughness: 0.5 });\n"
                    "  for (let i = 0; i < 40; i++) {\n"
                    "    const bx = (Math.random() - 0.5) * 1600;\n"
                    "    const bz = (Math.random() - 0.5) * 1600;\n"
                    "    const bh = 20 + Math.random() * 60;\n"
                    "    const bGeo = new THREE.BoxGeometry(30 + Math.random() * 30, bh, 30 + Math.random() * 30);\n"
                    "    const bMesh = new THREE.Mesh(bGeo, buildingMat);\n"
                    "    bMesh.position.set(bx, bh / 2, bz);\n"
                    "    scene.add(bMesh);\n"
                    "  }\n\n"
                    "  // 4. Player Military Drone Model\n"
                    "  const drone = new THREE.Group();\n"
                    "  const bodyMat = new THREE.MeshStandardMaterial({ color: 0x242e38, metalness: 0.8, roughness: 0.3 });\n"
                    "  const accentMat = new THREE.MeshStandardMaterial({ color: 0x00ff88, emissive: 0x00ff88, emissiveIntensity: 0.5 });\n"
                    "  const droneBody = new THREE.Mesh(new THREE.BoxGeometry(1.6, 0.4, 2.6), bodyMat);\n"
                    "  drone.add(droneBody);\n"
                    "  const wingMat = new THREE.MeshStandardMaterial({ color: 0x111827, metalness: 0.7 });\n"
                    "  const wings = new THREE.Mesh(new THREE.BoxGeometry(6.0, 0.1, 0.8), wingMat);\n"
                    "  wings.position.set(0, 0.1, 0.2);\n"
                    "  drone.add(wings);\n"
                    "  // Rotors\n"
                    "  const rotors = [];\n"
                    "  const rotorOffsets = [\n"
                    "    [-2.8, 0.3, 0.2], [2.8, 0.3, 0.2], [-1.0, 0.3, 1.4], [1.0, 0.3, 1.4]\n"
                    "  ];\n"
                    "  rotorOffsets.forEach(([rx, ry, rz]) => {\n"
                    "    const blade = new THREE.Mesh(new THREE.BoxGeometry(1.6, 0.04, 0.12), accentMat);\n"
                    "    blade.position.set(rx, ry, rz);\n"
                    "    drone.add(blade);\n"
                    "    rotors.push(blade);\n"
                    "  });\n"
                    "  drone.position.set(0, 45, 0);\n"
                    "  scene.add(drone);\n\n"
                    "  // 5. Hostile Enemy Drones\n"
                    "  const enemies = [];\n"
                    "  const enemyMat = new THREE.MeshStandardMaterial({ color: 0xaa2222, emissive: 0xff1111, emissiveIntensity: 0.4 });\n"
                    "  function spawnEnemy(x, y, z) {\n"
                    "    const eGroup = new THREE.Group();\n"
                    "    const eMesh = new THREE.Mesh(new THREE.OctahedronGeometry(2.2, 0), enemyMat);\n"
                    "    eGroup.add(eMesh);\n"
                    "    eGroup.position.set(x, y, z);\n"
                    "    eGroup.userData = { hp: 100, maxHp: 100, initialY: y, speed: 0.4 + Math.random() * 0.4 };\n"
                    "    scene.add(eGroup);\n"
                    "    enemies.push(eGroup);\n"
                    "  }\n"
                    "  for (let i = 0; i < 8; i++) {\n"
                    "    const ang = (i / 8) * Math.PI * 2;\n"
                    "    const dist = 120 + Math.random() * 180;\n"
                    "    spawnEnemy(Math.cos(ang) * dist, 35 + Math.random() * 30, Math.sin(ang) * dist);\n"
                    "  }\n\n"
                    "  // 6. Projectiles and Particle Explosions\n"
                    "  const bullets = [];\n"
                    "  const bulletMat = new THREE.MeshBasicMaterial({ color: 0x00ffff });\n"
                    "  const particles = [];\n"
                    "  function spawnExplosion(pos) {\n"
                    "    playBoom();\n"
                    "    for (let i = 0; i < 24; i++) {\n"
                    "      const p = new THREE.Mesh(new THREE.BoxGeometry(0.3, 0.3, 0.3), new THREE.MeshBasicMaterial({ color: Math.random() > 0.5 ? 0xff4400 : 0xffcc00 }));\n"
                    "      p.position.copy(pos);\n"
                    "      p.userData = {\n"
                    "        vx: (Math.random() - 0.5) * 1.6,\n"
                    "        vy: (Math.random() - 0.2) * 1.6,\n"
                    "        vz: (Math.random() - 0.5) * 1.6,\n"
                    "        life: 1.0\n"
                    "      };\n"
                    "      scene.add(p);\n"
                    "      particles.push(p);\n"
                    "    }\n"
                    "  }\n\n"
                    "  // 7. Flight Physics State\n"
                    "  const keys = {};\n"
                    "  let speed = 0;\n"
                    "  let droneYaw = 0;\n"
                    "  let dronePitch = 0;\n"
                    "  let droneRoll = 0;\n"
                    "  let score = 0;\n"
                    "  let ammo = 500;\n"
                    "  let hull = 100;\n"
                    "  let lastShotTime = 0;\n\n"
                    "  window.addEventListener('keydown', (e) => {\n"
                    "    keys[e.code] = true;\n"
                    "    initAudio();\n"
                    "    if (e.code === 'KeyR') {\n"
                    "      drone.position.set(0, 45, 0);\n"
                    "      speed = 0;\n"
                    "      hull = 100;\n"
                    "    }\n"
                    "  });\n"
                    "  window.addEventListener('keyup', (e) => { keys[e.code] = false; });\n\n"
                    "  function shoot() {\n"
                    "    if (ammo <= 0) return;\n"
                    "    const now = performance.now();\n"
                    "    if (now - lastShotTime < 140) return;\n"
                    "    lastShotTime = now;\n"
                    "    ammo--;\n"
                    "    playLaser();\n\n"
                    "    const forward = new THREE.Vector3(0, 0, -1).applyQuaternion(drone.quaternion);\n"
                    "    const b = new THREE.Mesh(new THREE.CylinderGeometry(0.08, 0.08, 1.4), bulletMat);\n"
                    "    b.quaternion.copy(drone.quaternion);\n"
                    "    b.rotateX(Math.PI / 2);\n"
                    "    b.position.copy(drone.position).add(forward.clone().multiplyScalar(2.0));\n"
                    "    b.userData = { vel: forward.multiplyScalar(4.5), life: 120 };\n"
                    "    scene.add(b);\n"
                    "    bullets.push(b);\n"
                    "  }\n\n"
                    "  // 8. Main Loop & Physics Update\n"
                    "  function animate() {\n"
                    "    requestAnimationFrame(animate);\n\n"
                    "    // Rotors spin\n"
                    "    rotors.forEach(r => { r.rotation.y += 0.8; });\n\n"
                    "    // Flight controls\n"
                    "    const accel = keys['ShiftLeft'] ? 0.06 : 0.03;\n"
                    "    const maxSpd = keys['ShiftLeft'] ? 2.8 : 1.6;\n"
                    "    if (keys['KeyW'] || keys['ArrowUp']) speed = Math.min(speed + accel, maxSpd);\n"
                    "    else if (keys['KeyS'] || keys['ArrowDown']) speed = Math.max(speed - accel * 1.5, -0.4);\n"
                    "    else speed *= 0.98; // Drag damping\n\n"
                    "    if (keys['KeyA'] || keys['ArrowLeft']) {\n"
                    "      droneYaw += 0.03;\n"
                    "      droneRoll = THREE.MathUtils.lerp(droneRoll, 0.4, 0.1);\n"
                    "    } else if (keys['KeyD'] || keys['ArrowRight']) {\n"
                    "      droneYaw -= 0.03;\n"
                    "      droneRoll = THREE.MathUtils.lerp(droneRoll, -0.4, 0.1);\n"
                    "    } else {\n"
                    "      droneRoll = THREE.MathUtils.lerp(droneRoll, 0, 0.1);\n"
                    "    }\n\n"
                    "    if (keys['Space']) shoot();\n\n"
                    "    // Update drone attitude & motion\n"
                    "    dronePitch = THREE.MathUtils.lerp(dronePitch, (speed / maxSpd) * 0.35, 0.1);\n"
                    "    drone.rotation.set(0, 0, 0);\n"
                    "    drone.rotation.y = droneYaw;\n"
                    "    drone.rotation.x = dronePitch;\n"
                    "    drone.rotation.z = droneRoll;\n\n"
                    "    const forward = new THREE.Vector3(0, 0, -1).applyQuaternion(drone.quaternion);\n"
                    "    drone.position.add(forward.multiplyScalar(speed));\n"
                    "    if (drone.position.y < 4) drone.position.y = 4;\n\n"
                    "    // Third-person camera follow\n"
                    "    const camOffset = new THREE.Vector3(0, 4.5, 12).applyAxisAngle(new THREE.Vector3(0, 1, 0), droneYaw);\n"
                    "    camera.position.lerp(drone.position.clone().add(camOffset), 0.15);\n"
                    "    camera.lookAt(drone.position.clone().add(forward.clone().multiplyScalar(20)));\n\n"
                    "    // Update projectiles\n"
                    "    for (let i = bullets.length - 1; i >= 0; i--) {\n"
                    "      const b = bullets[i];\n"
                    "      b.position.add(b.userData.vel);\n"
                    "      b.userData.life--;\n\n"
                    "      // Hit detection with enemies\n"
                    "      let hit = false;\n"
                    "      for (let j = enemies.length - 1; j >= 0; j--) {\n"
                    "        const e = enemies[j];\n"
                    "        if (b.position.distanceTo(e.position) < 3.5) {\n"
                    "          e.userData.hp -= 35;\n"
                    "          hit = true;\n"
                    "          if (e.userData.hp <= 0) {\n"
                    "            spawnExplosion(e.position);\n"
                    "            scene.remove(e);\n"
                    "            enemies.splice(j, 1);\n"
                    "            score++;\n"
                    "          }\n"
                    "          break;\n"
                    "        }\n"
                    "      }\n"
                    "      if (hit || b.userData.life <= 0 || b.position.y < 0) {\n"
                    "        scene.remove(b);\n"
                    "        bullets.splice(i, 1);\n"
                    "      }\n"
                    "    }\n\n"
                    "    // Update particle explosions\n"
                    "    for (let i = particles.length - 1; i >= 0; i--) {\n"
                    "      const p = particles[i];\n"
                    "      p.position.x += p.userData.vx;\n"
                    "      p.position.y += p.userData.vy;\n"
                    "      p.position.z += p.userData.vz;\n"
                    "      p.userData.life -= 0.03;\n"
                    "      p.scale.multiplyScalar(0.96);\n"
                    "      if (p.userData.life <= 0) {\n"
                    "        scene.remove(p);\n"
                    "        particles.splice(i, 1);\n"
                    "      }\n"
                    "    }\n\n"
                    "    // Enemy patrol\n"
                    "    const time = performance.now() * 0.001;\n"
                    "    enemies.forEach((e, idx) => {\n"
                    "      e.position.y = e.userData.initialY + Math.sin(time * 2 + idx) * 3;\n"
                    "      e.rotation.y += 0.02;\n"
                    "    });\n\n"
                    "    // Update HUD\n"
                    "    const altEl = document.getElementById('altVal');\n"
                    "    const spdEl = document.getElementById('spdVal');\n"
                    "    const scoreEl = document.getElementById('scoreVal');\n"
                    "    const hpEl = document.getElementById('hpVal');\n"
                    "    const ammoEl = document.getElementById('ammoVal');\n"
                    "    if (altEl) altEl.textContent = Math.round(drone.position.y);\n"
                    "    if (spdEl) spdEl.textContent = Math.round(Math.abs(speed) * 120);\n"
                    "    if (scoreEl) scoreEl.textContent = score;\n"
                    "    if (hpEl) hpEl.textContent = hull + '%';\n"
                    "    if (ammoEl) ammoEl.textContent = ammo;\n\n"
                    "    renderer.render(scene, camera);\n"
                    "  }\n"
                    "  animate();\n\n"
                    "  window.addEventListener('resize', () => {\n"
                    "    camera.aspect = window.innerWidth / window.innerHeight;\n"
                    "    camera.updateProjectionMatrix();\n"
                    "    renderer.setSize(window.innerWidth, window.innerHeight);\n"
                    "  });\n"
                    "});\n"
                )
            elif is_threejs:
                js_content = (
                    f"// {title} - Three.js 3D Game\n"
                    f"console.log('{title} 3D initialized.');\n\n"
                    "window.addEventListener('DOMContentLoaded', () => {\n"
                    "  if (typeof THREE === 'undefined') {\n"
                    "    console.warn('Three.js CDN not loaded; falling back to canvas.');\n"
                    "    return;\n"
                    "  }\n\n"
                    "  // 1. Scene, Camera, Renderer\n"
                    "  const scene = new THREE.Scene();\n"
                    "  scene.background = new THREE.Color(0x0d0d1a);\n"
                    "  const camera = new THREE.PerspectiveCamera(75, window.innerWidth / window.innerHeight, 0.1, 1000);\n"
                    "  camera.position.set(0, 2, 5);\n\n"
                    "  const renderer = new THREE.WebGLRenderer({ antialias: true });\n"
                    "  renderer.setSize(window.innerWidth, window.innerHeight);\n"
                    "  renderer.setPixelRatio(window.devicePixelRatio);\n"
                    "  document.body.appendChild(renderer.domElement);\n\n"
                    "  // 2. Lighting\n"
                    "  const ambientLight = new THREE.AmbientLight(0xffffff, 0.5);\n"
                    "  scene.add(ambientLight);\n"
                    "  const pointLight = new THREE.PointLight(0x00ff88, 2, 50);\n"
                    "  pointLight.position.set(5, 5, 5);\n"
                    "  scene.add(pointLight);\n\n"
                    "  // 3. 3D Mesh (Neon Cube)\n"
                    "  const geometry = new THREE.BoxGeometry(1.5, 1.5, 1.5);\n"
                    "  const material = new THREE.MeshStandardMaterial({\n"
                    "    color: 0x00ff88,\n"
                    "    roughness: 0.2,\n"
                    "    metalness: 0.8,\n"
                    "  });\n"
                    "  const cube = new THREE.Mesh(geometry, material);\n"
                    "  scene.add(cube);\n\n"
                    "  // 4. Ground Grid\n"
                    "  const grid = new THREE.GridHelper(20, 20, 0x00ff88, 0x333355);\n"
                    "  grid.position.y = -1.5;\n"
                    "  scene.add(grid);\n\n"
                    "  // 5. Window Resize Handler\n"
                    "  window.addEventListener('resize', () => {\n"
                    "    camera.aspect = window.innerWidth / window.innerHeight;\n"
                    "    camera.updateProjectionMatrix();\n"
                    "    renderer.setSize(window.innerWidth, window.innerHeight);\n"
                    "  });\n\n"
                    "  // 6. 60 FPS Animation Loop\n"
                    "  function animate() {\n"
                    "    requestAnimationFrame(animate);\n"
                    "    cube.rotation.x += 0.01;\n"
                    "    cube.rotation.y += 0.015;\n"
                    "    renderer.render(scene, camera);\n"
                    "  }\n"
                    "  animate();\n"
                    "});\n"
                )
            else:
                js_content = (
                    f"// {title} - Main JavaScript Entry\n"
                    f"console.log('{title} initialized.');\n"
                    "window.addEventListener('DOMContentLoaded', () => {\n"
                    "  const canvas = document.getElementById('mainCanvas');\n"
                    "  if (canvas) {\n"
                    "    canvas.width = 800;\n"
                    "    canvas.height = 600;\n"
                    "    const ctx = canvas.getContext('2d');\n"
                    "    ctx.fillStyle = '#00f';\n"
                    "    ctx.fillRect(50, 50, 100, 100);\n"
                    "  }\n"
                    "});\n"
                )
            script_js.write_text(js_content, encoding="utf-8")
            created_files.append("script.js")

        if not readme_md.exists():
            if is_drone_game:
                readme_body = (
                    f"# {title} - Realistic Military Drone Shooter 3D\n\n"
                    "Tactical 3D combat drone flight simulation built with Three.js.\n\n"
                    "## Controls\n"
                    "- **W / Up Arrow**: Pitch down & accelerate forward\n"
                    "- **S / Down Arrow**: Pitch up & brake / fly backward\n"
                    "- **A / Left Arrow**: Bank left & yaw heading left\n"
                    "- **D / Right Arrow**: Bank right & yaw heading right\n"
                    "- **Left Shift**: Afterburner boost (extra speed)\n"
                    "- **Spacebar**: Rapid-fire autocannon / laser bolts\n"
                    "- **R**: Reset UAV position and hull status\n\n"
                    "## Getting Started\n"
                    "Open `index.html` in any modern web browser (Chrome, Edge, Firefox).\n"
                )
            else:
                readme_body = f"# {title}\n\nProject initialized by HUGUR.\n\n## Getting Started\nOpen `index.html` in your web browser to run the project.\n"
            readme_md.write_text(readme_body, encoding="utf-8")
            created_files.append("README.md")

    # 2. Python project
    elif any(
        k in prompt_lower for k in ("python", "py", "script", "api", "backend", "ai")
    ):
        main_py = target_path / "main.py"
        req_txt = target_path / "requirements.txt"
        readme_md = target_path / "README.md"
        gitignore = target_path / ".gitignore"

        title = target_path.name
        if not main_py.exists():
            main_py.write_text(
                f'#!/usr/bin/env python3\n"""{title} - Main application entry point."""\n\ndef main():\n    print("Hello from {title}!")\n\nif __name__ == "__main__":\n    main()\n',
                encoding="utf-8",
            )
            created_files.append("main.py")

        if not req_txt.exists():
            req_txt.write_text("# Dependencies\n", encoding="utf-8")
            created_files.append("requirements.txt")

        if not readme_md.exists():
            readme_md.write_text(
                f"# {title}\n\nProject initialized by HUGUR.\n\n## Run\n```bash\npython main.py\n```\n",
                encoding="utf-8",
            )
            created_files.append("README.md")

        if not gitignore.exists():
            gitignore.write_text("__pycache__/\n*.pyc\n.env\nvenv/\n", encoding="utf-8")
            created_files.append(".gitignore")

    # 3. Custom / General project
    else:
        title = target_path.name
        readme_md = target_path / "README.md"
        main_file = target_path / "main.py"

        if not readme_md.exists():
            readme_md.write_text(
                f"# {title}\n\nProject initialized by HUGUR.\nDescription: {project_type_or_prompt or 'New project'}\n",
                encoding="utf-8",
            )
            created_files.append("README.md")

        if not main_file.exists():
            main_file.write_text(
                f"# {title}\ndef main():\n    print('Project {title} initialized.')\n\nif __name__ == '__main__':\n    main()\n",
                encoding="utf-8",
            )
            created_files.append("main.py")

    file_bullets = (
        "\n  - " + "\n  - ".join(created_files)
        if created_files
        else "  (directory already existed)"
    )
    msg = (
        f"[Successfully initialized new project in {target_path}]\n"
        f"Files created:{file_bullets}"
    )
    return True, msg, created_files


def analyze_and_fix_bugs(
    target_str: str,
    instructions: str = "",
    stream=sys.stdout,
    executor: Callable[[list[str]], int] | None = None,
) -> tuple[bool, str, list[str]]:
    """
    Analyzes a target file or project folder for bugs, errors, and logic flaws,
    creates .bak backup(s), validates syntax, and applies fixes directly to the file(s).
    Returns (success, report, fixed_files).
    """
    clean_target = (target_str or "").strip().strip('"').strip("'")
    if not clean_target or clean_target == ".":
        active_p = get_active_project_dir()
        if active_p and active_p.is_dir():
            clean_target = str(active_p)
        else:
            clean_target = "."

    resolved = resolve_target_file(clean_target)
    is_file = resolved is not None and resolved.is_file()
    is_dir = False
    if not is_file:
        cand_dir = Path(clean_target).expanduser().resolve()
        if cand_dir.is_dir():
            is_dir = True
            resolved = cand_dir

    if resolved is None or (not is_file and not is_dir):
        return (
            False,
            f"Error: Target '{clean_target}' not found (must be an existing file or project directory).",
            [],
        )

    assert resolved is not None
    fixed_files: list[str] = []
    reports: list[str] = []

    if is_file:
        files_to_check = [resolved]
        project_dir = resolved.parent
    else:
        project_dir = resolved
        exts = (
            ".js",
            ".py",
            ".html",
            ".htm",
            ".css",
            ".jsx",
            ".ts",
            ".tsx",
            ".rs",
            ".json",
        )
        priority_order = (
            "script.js",
            "main.py",
            "app.py",
            "index.html",
            "style.css",
            "package.json",
        )
        files_to_check = []
        seen_paths = set()
        for pname in priority_order:
            pp = resolved / pname
            if pp.is_file():
                files_to_check.append(pp)
                seen_paths.add(pp.resolve())
        for p in sorted(resolved.rglob("*")):
            if p.is_file() and p.suffix.lower() in exts:
                parts = p.parts
                if any(
                    j in parts
                    for j in (
                        ".git",
                        "node_modules",
                        "__pycache__",
                        ".venv",
                        "venv",
                        "dist",
                        "build",
                    )
                ):
                    continue
                if p.name.endswith(".bak") or p.name.endswith(".candidate"):
                    continue
                rp = p.resolve()
                if rp not in seen_paths:
                    files_to_check.append(p)
                    seen_paths.add(rp)
                if len(files_to_check) >= 5:
                    break
        # Note: preserve existing project layout; prioritize main entry files up to 5 files
        files_to_check = files_to_check[:5]

    if not files_to_check:
        return False, f"No code files found in '{resolved}' to analyze.", []

    exec_fn: Callable[[list[str]], int]
    if executor is None:
        ok_svc, msg_svc = _preflight_ollama_interactive(stream)
        if not ok_svc:
            return False, f"Error: {msg_svc}", []
        exec_fn = execute_subcommand
    else:
        exec_fn = executor

    block_pattern = re.compile(
        r"(?:(?:###|####)\s*(?:\d+\.\s*)?(?:File:?\s*)?([a-zA-Z0-9_\-\.]+)[^\n]*\r?\n)?```([a-zA-Z0-9_\-]+)?\r?\n([\s\S]*?)(?:\r?\n```|\Z)"
    )

    for fpath in files_to_check:
        try:
            orig_content = fpath.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            try:
                orig_content = fpath.read_text(encoding="cp1252")
            except Exception:
                _diagnostic_log.debug(
                    "Optional operation unavailable in analyze_and_fix_bugs"
                )
                continue
        except Exception:
            _diagnostic_log.debug(
                "Optional operation unavailable in analyze_and_fix_bugs"
            )
            continue

        if not orig_content.strip():
            continue

        suffix = fpath.suffix.lstrip(".").lower()
        lang_map = {
            "html": "html",
            "htm": "html",
            "py": "python",
            "js": "javascript",
            "ts": "typescript",
            "rs": "rust",
            "css": "css",
            "json": "json",
        }
        lang = lang_map.get(suffix, suffix or "text")
        sibling_ctx = _collect_sibling_project_context(
            project_dir, exclude_names={fpath.name}, max_chars=2600
        )

        fix_prompt = (
            f"You are an expert software debugger and code quality auditor.\n"
            f"Analyze the following file '{fpath.name}' for bugs, syntax errors, and runtime/gameplay issues:\n"
            f"```{lang}\n{orig_content}\n```\n"
            f"{sibling_ctx}\n"
            f"User notes / issues:\n{instructions or 'Identify and fix all bugs, syntax errors, broken imports, and logic flaws.'}\n\n"
            f"Tasks:\n"
            f"1. State clearly what bugs or issues were found and how they were fixed.\n"
            f"2. Output the COMPLETE fixed file(s) inside fenced code block(s) (```\n{lang} ... ```) with NO placeholders or '... rest of code' omissions.\n"
            f"If a fix also requires updating a sibling file in the project, label each block with '### File: <filename>' above its code block."
        )

        spinner = ThinkingSpinner(stream)
        capture = CaptureStream(stream, on_first_write=spinner.stop)
        stderr_buf = io.StringIO()
        prev_failover = os.environ.get("PAI_DISABLE_CHAT_FAILOVER")
        os.environ["PAI_DISABLE_CHAT_FAILOVER"] = "1"
        rc = 0
        try:
            spinner.start()
            chat_cmd = ["chat"]
            if _active_model_override:
                chat_cmd += ["--model", _active_model_override]
            chat_cmd += ["--", fix_prompt]
            with (
                contextlib.redirect_stdout(capture),
                contextlib.redirect_stderr(stderr_buf),
            ):
                rc = exec_fn(chat_cmd)
        except KeyboardInterrupt:
            return False, "Operation cancelled by user.", fixed_files
        except Exception as e:
            reports.append(f"Error analyzing '{fpath.name}': {e}")
            continue
        finally:
            spinner.stop()
            if prev_failover is None:
                os.environ.pop("PAI_DISABLE_CHAT_FAILOVER", None)
            else:
                os.environ["PAI_DISABLE_CHAT_FAILOVER"] = prev_failover

        model_out = capture.getvalue()
        err_out = stderr_buf.getvalue()
        if (
            rc != 0
            or _is_ollama_offline_text(err_out)
            or _is_ollama_offline_text(model_out)
        ):
            err_msg = (
                err_out or model_out or f"Model command failed (exit code {rc})"
            ).strip()
            if _is_ollama_offline_text(err_msg):
                return False, f"Error: {err_msg}", fixed_files
            if not model_out.strip():
                reports.append(f"Error analyzing '{fpath.name}': {err_msg}")
                continue

        if not model_out or not model_out.strip():
            continue

        extracted = list(block_pattern.finditer(model_out))
        explanation = (
            model_out.split("```")[0].strip()
            if "```" in model_out
            else "Applied bug fixes to file."
        )
        expl_text = (
            "\n".join(explanation.splitlines()[:6])
            if explanation
            else "Identified and resolved code issues."
        )

        candidate_writes: list[tuple[Path, str, str]] = []
        if extracted:
            for m in extracted:
                blk_fname = m.group(1)
                blk_body = m.group(3).strip()
                if len(blk_body) <= 10:
                    continue
                if blk_fname:
                    dest_p = project_dir / Path(blk_fname).name
                    if (
                        not dest_p.is_file()
                        and fpath.name.lower() == Path(blk_fname).name.lower()
                    ):
                        dest_p = fpath
                else:
                    dest_p = fpath
                existing_t = (
                    dest_p.read_text(encoding="utf-8", errors="replace")
                    if dest_p.is_file()
                    else orig_content
                )
                candidate_writes.append((dest_p, blk_body, existing_t))
        else:
            candidate_writes.append((fpath, model_out.strip(), orig_content))

        # Keep only the longest block per destination file so explanatory snippets don't clobber main fix
        best_by_dest: dict[Path, tuple[str, str]] = {}
        for dest_p, blk_body, existing_t in candidate_writes:
            prev_pair = best_by_dest.get(dest_p)
            if prev_pair is None or len(blk_body) > len(prev_pair[0]):
                best_by_dest[dest_p] = (blk_body, existing_t)

        for dest_p, (raw_fixed_code, existing_t) in best_by_dest.items():
            fixed_code = raw_fixed_code
            if existing_t and _has_truncation_stub_marker(existing_t, fixed_code):
                cand_path = dest_p.with_name(dest_p.name + ".candidate")
                try:
                    cand_path.write_text(fixed_code, encoding="utf-8")
                except Exception:
                    _diagnostic_log.debug(
                        "Optional operation unavailable in analyze_and_fix_bugs"
                    )
                reports.append(
                    f"=== Bug Fix Skipped (Incomplete Output): {dest_p.name} ===\n"
                    f"Model output looked truncated/stubbed; original preserved.\n"
                    f"[Draft saved: {cand_path}]"
                )
                continue

            syntax_err = _verify_generated_syntax(dest_p, fixed_code)
            if syntax_err is not None:
                repaired = _repair_code_syntax(
                    dest_p, fixed_code, syntax_err, exec_fn, stream
                )
                if repaired is not None and not (
                    existing_t and _has_truncation_stub_marker(existing_t, repaired)
                ):
                    fixed_code = repaired
                else:
                    cand_path = dest_p.with_name(dest_p.name + ".candidate")
                    try:
                        cand_path.write_text(fixed_code, encoding="utf-8")
                    except Exception:
                        _diagnostic_log.debug(
                            "Optional operation unavailable in analyze_and_fix_bugs"
                        )
                    reports.append(
                        f"=== Bug Fix Rejected (Syntax Validation Failed): {dest_p.name} ===\n"
                        f"{syntax_err}\n[Draft saved: {cand_path}]"
                    )
                    continue

            bak_path = dest_p.with_suffix(dest_p.suffix + ".bak")
            try:
                if existing_t:
                    bak_path.write_text(existing_t, encoding="utf-8")
            except Exception:
                _diagnostic_log.debug(
                    "Optional operation unavailable in analyze_and_fix_bugs"
                )

            try:
                dest_p.write_text(fixed_code, encoding="utf-8")
                if str(dest_p) not in fixed_files:
                    fixed_files.append(str(dest_p))
                reports.append(
                    f"=== Bug Fix Report: {dest_p.name} ===\n"
                    f"{expl_text}\n"
                    f"[Updated: {dest_p}]\n"
                    f"[Backup: {bak_path}]"
                )
            except Exception as e:
                reports.append(f"Error writing fixed file '{dest_p}': {e}")

    if not fixed_files:
        detail = (
            "\n\n".join(reports)
            if reports
            else "No fixes applied. (Code was clean or model returned empty response)"
        )
        return False, detail, []

    return True, "\n\n".join(reports), fixed_files


# =============================================================================
# Browser Integration
# =============================================================================


def open_in_browser(target: str | None = None, stream=sys.stdout) -> tuple[bool, str]:
    """
    Opens a file, project preview, or URL in the system's default web browser.
    Auto-detects index.html, game.html, or common web files if no target is provided.
    Works cross-platform (Windows, Linux, macOS) using standard library webbrowser.
    """
    target_str = (target or "").strip()

    # 1. URL handling (http://, https://, file://)
    if target_str.startswith(("http://", "https://", "file://")):
        try:
            webbrowser.open(target_str)
            return True, f"Opened URL in default browser: {target_str}"
        except Exception as e:
            return False, f"Failed to open URL in browser: {e}"

    # 2. File / Directory target resolution
    target_path: Path | None = None
    if target_str:
        resolved = resolve_target_file(target_str)
        if resolved and resolved.exists():
            target_path = resolved
        else:
            cand = Path(target_str).expanduser()
            if not cand.is_absolute():
                cand = (Path.cwd() / cand).resolve()
            if cand.exists():
                target_path = cand
            else:
                cand_html = cand.with_suffix(".html")
                if cand_html.exists():
                    target_path = cand_html

    # 3. Auto-detection if no target or target not found
    if not target_path or not target_path.exists():
        if target_str:
            return False, f"File or path not found: '{target_str}'"

        cwd = Path.cwd()
        for common_name in ("index.html", "game.html", "main.html", "app.html"):
            cand = cwd / common_name
            if cand.is_file():
                target_path = cand
                break

        if not target_path:
            for sub_cand in cwd.glob("*/index.html"):
                if sub_cand.is_file():
                    target_path = sub_cand
                    break

        if not target_path:
            return False, (
                "No target specified and no index.html or game.html found in current directory.\n"
                "Usage: /open <file|url> (e.g. /open Downloads\\game.html or /open index.html)"
            )

    # 4. If directory, look for index.html or game.html inside it
    if target_path.is_dir():
        for sub_file in ("index.html", "game.html", "main.html", "app.html"):
            cand = target_path / sub_file
            if cand.is_file():
                target_path = cand
                break

    try:
        uri = target_path.resolve().as_uri()
        webbrowser.open(uri)
        return True, f"Opened '{target_path.name}' in default browser: {target_path}"
    except Exception as e:
        return False, f"Failed to open browser: {e}"


# =============================================================================
# Agentic Persistent Skills & Self-Learning System
# =============================================================================
