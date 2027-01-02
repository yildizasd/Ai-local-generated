# Laporan modularisasi Fase D

Arena tetap memakai Vanilla JS dan Native ES Modules. Seluruh modul baru memakai JSDoc dengan `// @ts-check`. Ekstraksi mengurangi `main.js` dari 5.396 menjadi 902 baris.

## Batas modul

- `config/weather.js` memuat lima preset HDR, urutan Otomatis, dan kualitas High, High150, serta Medium. `core/weather.js` mengelola transisi 2,1 detik, interval 60–90 detik, angin, fase awan, kilat HDR, antrean guntur, dan Gamma. `main.js` meneruskan intensitas hujan ke `audio/ambience.js` dan jarak guntur ke `audio/sfx.js`.
- `render/renderer.js` menyiapkan kamera, culling, LOD, dan batch. Urutan draw tetap shadow depth, forward opaque dan sky, cutout, air sungai, FX, lalu boss bar. `render/weatherUniforms.js` berbagi pengisian uniform cuaca antara bake IBL dan forward pass. `render/gpuTimer.js` menangani query asinkron untuk HUD dan benchmark.
- `render/meshes.js` memiliki geometri dan buffer instancing. Renderer membaca revisi kawah dan offset origin untuk menentukan kapan ubin clipmap perlu diperbarui. `main.js` menyiapkan pose staf dan titik bidik Arise sebelum renderer membaca state.
- `render/textures.js` memiliki tekstur GPU, PBR prosedural, slot tetap, dan upload sub-rect RGBA8. Dunia memiliki buffer CPU. `main.js` mengakui upload setelah pengiriman sehingga renderer membaca dirty bounds tanpa menulis state dunia.
- `render/ibl.js` memiliki dua tekstur equirectangular 256×128, mip dasar HDR dan empat mip prefilter, serta pertukaran slot A/B di akhir crossfade. `render/shadow.js` memiliki target depth, snapping dalam koordinat dunia, dan shadow pass. Alokasi shadow map memakai slot 13 agar pergantian kualitas menjaga binding kawah pada slot 0.
- `render/fx.js` memiliki buffer partikel 2.000 slot, hujan GPU 1.272 instance dalam satu draw call, decal, telegraph, dan sprite. Daftar batch dan scratch buffer dipakai ulang. Upload burst memakai offset dan panjang WebGL2 untuk menghindari alokasi view TypedArray per frame.

## Slot tekstur

| Slot | Isi | Sampler |
|---|---|---|
| `TEXTURE0` | Kawah `farDeltaTex` | `uFarDelta` |
| `TEXTURE1` | Rumput PBR | `uGroundGrass` |
| `TEXTURE2` | Batuan tanah PBR | `uGroundRock` |
| `TEXTURE3` | Normal tanah | `uGroundNormal` |
| `TEXTURE4` | Albedo batu | `uStoneAlbedo` |
| `TEXTURE5` | Normal batu | `uStoneNormal` |
| `TEXTURE6` | Albedo kulit pohon | `uBarkAlbedo` |
| `TEXTURE7` | Normal kulit pohon | `uBarkNormal` |
| `TEXTURE8` | Albedo daun | `uLeafAlbedo` |
| `TEXTURE9` | Normal air | `uWaterNormal` |
| `TEXTURE10` | Kedalaman, aliran, dan busa `waterFlowTex` | `uWaterFlow` |
| `TEXTURE11` | IBL A | `uIblA` |
| `TEXTURE12` | IBL B | `uIblB` |
| `TEXTURE13` | Peta kedalaman bayangan | `uShadowMap` |
| `TEXTURE14` | Sumber mip sementara saat bake IBL | `uSrcTex` |

## Peta 42 sumber shader

Setiap baris berisi pasangan vertex dan fragment dalam urutan `shaderSource`. `render/shaders/programs.js` mendaftarkan 21 pasangan. `common.js` menyediakan header dan potongan GLSL bersama.

| Program | Vertex | Fragment | Modul sumber |
|---|---|---|---|
| IBL Sky Bake | `iblBakeVS` | `buildIblSkyBakeFS` | `shaders/world.js` |
| IBL Prefilter | `iblBakeVS` | `buildIblPrefilterFS` | `shaders/world.js` |
| Langit | `skyVS` | `buildSkyFS` | `shaders/world.js` |
| Medan | `terrainVS` | `buildTerrainFS` | `shaders/world.js` |
| Hutan & Reruntuhan Opaque | `envVS` | `buildEnvOpaqueFS` | `shaders/world.js` |
| Semak Cutout | `envVS` | `buildEnvCutoutFS` | `shaders/world.js` |
| Jembatan Modular | `bridgeVS` | `buildEnvOpaqueFS` | `shaders/world.js` |
| Puing 3D | `debrisVS` | `buildDebrisFS` | `shaders/world.js` |
| Sungai Dinamis | `waterVS` | `buildWaterFS` | `shaders/world.js` |
| GPU Particles | `gpuPartVS` | `gpuPartFS` | `shaders/fx.js` |
| Karakter | `actorVS` | `buildActorFS` | `shaders/actors.js` |
| Efek permukaan | `groundVS` | `buildGroundFS` | `shaders/fx.js` |
| Portal | `billboardVS` | `buildPortalFS` | `shaders/fx.js` |
| Partikel | `billboardVS` | `buildSpriteFS` | `shaders/fx.js` |
| HP Bos | `bossBarVS` | `bossBarFS` | `shaders/actors.js` |
| Shadow Medan | `terrainShadowVS` | `shadowEmptyFS` | `shaders/world.js` |
| Shadow Env | `envShadowVS` | `shadowEmptyFS` | `shaders/world.js` |
| Shadow Jembatan | `bridgeShadowVS` | `shadowEmptyFS` | `shaders/world.js` |
| Shadow Puing | `debrisShadowVS` | `shadowEmptyFS` | `shaders/world.js` |
| Shadow Karakter | `actorShadowVS` | `shadowEmptyFS` | `shaders/actors.js`, `shaders/world.js` |
| Hujan GPU | `rainVS` | `rainFS` | `shaders/fx.js` |

## Verifikasi

| Pemeriksaan | Hasil |
|---|---|
| Sintaks dan tipe | `node --check` dan pemeriksaan ESM untuk 34 file JS. TypeScript 6.0.3 `--strict --checkJs --noEmit --target es2022 --module esnext` untuk 33 modul, mencakup seluruh modul baru dan dependensinya. |
| Graf impor | 156 sisi runtime mencakup entri HTML. 0 siklus, 0 impor terlarang, 0 impor eksternal, dan 0 `export let`. |
| Chrome headless | Chrome 159 dengan SwiftShader di `127.0.0.1`. Modul disajikan sebagai `text/javascript`. Tercatat 0 error konsol, JS, WebGL, dan CORS, 0 request eksternal, serta 0 panggilan `readPixels` oleh aplikasi. Setelah server ditutup, koneksi ke port 13306 menghasilkan `ECONNREFUSED`. |
| Shader dan frame awal | 42/42 sumber yang diterima `shaderSource` identik byte-per-byte dengan `lab/horde.html` pada kedua format IBL. `bossBarFS` memberi 0 kecocokan `uGamma`, tonemap, atau ACES. Frame awal mencatat 24 draw call pada Fase D dan baseline modular `HEAD`. |
| Cuaca dan kualitas | Lima preset diuji. Otomatis melewati lima interval pada rentang 60–90 detik. Transisi selesai dalam 2,1 detik, memakai smoothstep dan mengunci pilihan manual. High dan High150 memakai 2048², Medium 1024², dan Hujan Badai mencatat 0 shadow draw. |
| IBL dan audio | Dua tekstur lima mip dialokasikan sebagai RGBA16F, lalu RGBA8 RGBM pada uji fallback. Slot A/B bertukar setelah transisi. Pergantian di tengah transisi melakukan dua bake. Kilat mencapai uniform HDR, guntur masuk ke SFX, dan gain hujan mencapai ambience. SFX mencapai batas 12 voice. Esc, Audio OFF, dan visibilitychange membisukan audio. |
| Gamma | Nilai dibatasi pada 0,80–1,60. Luminans cuplikan arena naik dari 98,56 ke 147,42 pada skala 8 bit. Nilai 1,60 bertahan di `localStorage` dan dimuat kembali setelah reload. |
| Tekstur, FX, dan rebase | Kawah mengunggah sub-rect 35×35 pada slot 0. Solver air mengunggah dirty bounds 16×94 pada slot 10. Frame berikutnya tidak mengulang upload yang sama. Draw call Wyvern, telegraph, boss bar, debris, partikel 2.000 slot, dan hujan GPU tercatat. Rebase 960 m menjaga sinkronisasi kamera, clipmap, shader origin, proyeksi bayangan, dan posisi partikel. Reset Arena mengosongkan unit, puing, dan kawah serta mengunggah ulang kedua tekstur. |
| Regresi gameplay | Guard menolak seluruh tembakan sekutu dengan target invalid pada skenario pemanah, penyihir, lemparan batu, dan Wyvern. Satu target liar valid menghasilkan satu tembakan. Pool debris berisi 512 slot. Satu cast Mass Arise membangkitkan 64 dari 64 jasad dalam jangkauan. `window.__hordeDebug` dipakai untuk menguji skenario. |

Digest SHA-256 urutan sumber shader yang dipisahkan NUL:

- RGBA16F `a7a60a43411819e749c4e0f0521cc16958e229f477aec4749abee9d8686fcf83`
- RGBA8 RGBM `811b26a4faf04411539eb34ee006752985545c3521efe344385c024217b94c55`

## Sisa tanggung jawab Fase E

`main.js` masih memiliki kontrol DOM dan input, pointer lock, pause, HUD, benchmark dan log, perintah arena, penghubung audio, serta `window.__hordeDebug`. Fase E dapat memindahkan UI ke `ui/` dan menipiskan orkestrasi menjadi bootstrap, fixed-step simulation, persiapan frame, serta pemasangan layanan. Polesan produksi berada pada fase tersebut.

## Baris dan impor langsung

Path relatif terhadap `work_horde/`. Tabel mencatat impor runtime. Referensi tipe JSDoc tidak memuat modul di browser.

| File | Baris | Impor langsung |
|---|---:|---|
| `LAPORAN_FASE_D.md` | 150 | — |
| `audio/ambience.js` | 47 | — |
| `audio/engine.js` | 102 | — |
| `audio/sfx.js` | 134 | `config/constants.js`, `core/state.js` |
| `config/constants.js` | 223 | — |
| `config/weather.js` | 176 | — |
| `core/math.js` | 50 | `config/constants.js` |
| `core/state.js` | 91 | `config/constants.js` |
| `core/weather.js` | 325 | `config/constants.js`, `config/weather.js`, `core/math.js` |
| `index.html` | 118 | `main.js` |
| `main.js` | 902 | `config/constants.js`, `core/math.js`, `core/state.js`, `render/renderer.js`, `config/weather.js`, `core/weather.js`, `sim/combat.js`, `sim/player.js`, `sim/portals.js`, `sim/projectiles.js`, `sim/units.js`, `sim/wyvern.js`, `world/debris.js`, `world/deltaChunks.js`, `world/props.js`, `world/terrain.js`, `world/water.js`, `audio/engine.js`, `audio/sfx.js`, `audio/ambience.js` |
| `render/fx.js` | 471 | `config/constants.js`, `core/math.js`, `core/state.js`, `core/weather.js`, `sim/combat.js`, `sim/player.js`, `sim/portals.js`, `sim/projectiles.js`, `sim/units.js`, `world/terrain.js`, `world/water.js`, `render/meshes.js` |
| `render/gl.js` | 37 | `render/shaders/common.js` |
| `render/gpuTimer.js` | 75 | `core/math.js` |
| `render/ibl.js` | 131 | `render/textures.js`, `render/weatherUniforms.js` |
| `render/meshes.js` | 1344 | `config/constants.js`, `core/state.js`, `sim/combat.js`, `sim/projectiles.js`, `world/deltaChunks.js`, `world/props.js`, `world/terrain.js`, `world/water.js` |
| `render/renderer.js` | 487 | `config/constants.js`, `core/math.js`, `core/state.js`, `core/weather.js`, `sim/combat.js`, `sim/units.js`, `world/debris.js`, `world/props.js`, `world/terrain.js`, `world/water.js`, `render/fx.js`, `render/gpuTimer.js`, `render/ibl.js`, `render/meshes.js`, `render/shaders/programs.js`, `render/shadow.js`, `render/textures.js`, `render/weatherUniforms.js` |
| `render/shaders/actors.js` | 599 | `config/constants.js`, `sim/combat.js` |
| `render/shaders/common.js` | 384 | `config/constants.js`, `world/terrain.js` |
| `render/shaders/fx.js` | 437 | `render/shaders/common.js` |
| `render/shaders/programs.js` | 48 | `render/gl.js`, `render/shaders/common.js`, `render/shaders/world.js`, `render/shaders/actors.js`, `render/shaders/fx.js` |
| `render/shaders/world.js` | 660 | `render/shaders/common.js`, `world/terrain.js`, `world/water.js` |
| `render/shadow.js` | 203 | `core/state.js`, `core/weather.js`, `world/terrain.js`, `render/meshes.js`, `render/textures.js` |
| `render/textures.js` | 332 | `config/constants.js`, `core/math.js`, `world/water.js` |
| `render/weatherUniforms.js` | 33 | `core/weather.js` |
| `sim/combat.js` | 1161 | `config/constants.js`, `core/math.js`, `core/state.js`, `world/debris.js`, `world/deltaChunks.js`, `world/props.js`, `world/terrain.js`, `sim/portals.js`, `sim/projectiles.js`, `sim/units.js` |
| `sim/player.js` | 476 | `config/constants.js`, `core/math.js`, `core/state.js`, `world/props.js`, `world/terrain.js`, `sim/combat.js`, `sim/projectiles.js`, `sim/units.js` |
| `sim/portals.js` | 163 | `config/constants.js`, `core/math.js`, `core/state.js`, `world/props.js`, `world/terrain.js`, `sim/units.js` |
| `sim/projectiles.js` | 475 | `config/constants.js`, `core/math.js`, `core/state.js`, `world/props.js`, `world/terrain.js`, `sim/units.js` |
| `sim/units.js` | 358 | `config/constants.js`, `core/math.js`, `core/state.js`, `world/debris.js`, `world/terrain.js` |
| `sim/wyvern.js` | 262 | `config/constants.js`, `core/math.js`, `core/state.js`, `world/debris.js`, `world/props.js`, `world/terrain.js`, `sim/combat.js`, `sim/projectiles.js`, `sim/units.js` |
| `world/debris.js` | 246 | `config/constants.js`, `core/state.js`, `world/terrain.js` |
| `world/deltaChunks.js` | 186 | `config/constants.js`, `core/math.js`, `core/state.js` |
| `world/props.js` | 902 | `config/constants.js`, `core/math.js`, `core/state.js`, `sim/units.js`, `world/debris.js`, `world/deltaChunks.js`, `world/terrain.js` |
| `world/terrain.js` | 200 | `config/constants.js`, `core/math.js`, `core/state.js`, `world/deltaChunks.js` |
| `world/water.js` | 434 | `core/math.js`, `core/state.js`, `world/terrain.js` |

## Status Git

```text
 M work_horde/core/state.js
 M work_horde/main.js
 M work_horde/world/deltaChunks.js
 M work_horde/world/props.js
?? work_horde/LAPORAN_FASE_D.md
?? work_horde/config/weather.js
?? work_horde/core/weather.js
?? work_horde/render/fx.js
?? work_horde/render/gpuTimer.js
?? work_horde/render/ibl.js
?? work_horde/render/meshes.js
?? work_horde/render/renderer.js
?? work_horde/render/shaders/actors.js
?? work_horde/render/shaders/fx.js
?? work_horde/render/shaders/programs.js
?? work_horde/render/shaders/world.js
?? work_horde/render/shadow.js
?? work_horde/render/textures.js
?? work_horde/render/weatherUniforms.js
```
