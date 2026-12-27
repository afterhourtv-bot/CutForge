# IMF Application 2E

The `imf` preset creates one complete, unencrypted 2016 Application 2E package. Use a 1920×1080 progressive timeline at 24/1 fps with Rec.709 output. The image track is reversible JPEG 2000 IMF 2K_R level 4 in an AS-02 MXF. The input to compression is limited-range 10-bit 4:2:2 YCbCr from the float compositor. The SHA-256 digest of every decoded frame must equal the digest of the source planes before compression. The stereo AS-02 track contains 24-bit PCM at 48 kHz with MCA labels. Its decoded PCM is compared to the final mix. A silent timeline gets a PCM track of zeros, reported as `silence_generated`.

The profile currently excludes HDR, additional languages, subtitles, encryption, supplemental packages, custom timecode metadata and other sizes or rates. Timeline timecode remains an edit reference. Generated XML and MXF timestamps use the fixed reproducibility epoch 2000-01-01T00:00:00Z. Material, track and composition identifiers derive from the plan and rendered media. The content title and issuer are CutForge.

## Local toolchain

The following commands run in Bash on a Linux render host with FFmpeg 7.1, OpenJPEG 2.5.3 command-line tools, OpenSSL development headers, CMake 3.31, Make, a C++ compiler, a JDK 21 with source-file launch, curl, tar and a working CutForge installation. On Debian 13 the relevant packages include `ffmpeg libopenjp2-tools libssl-dev cmake build-essential openjdk-21-jdk-headless curl`. Dependencies live outside the project. Installation requires internet access. Rendering uses local tools and local files only.

From the CutForge checkout, use a new dependency directory and build CineCert asdcplib 2.13.3.

```bash
set -e
deps="$HOME/.local/share/cutforge-imf"
mkdir -p "$deps/src" "$deps/jars"
curl -fsSL 'https://codeload.github.com/cinecert/asdcplib/tar.gz/678127d7489071e191b1ca7a44476433d06ccc29' -o "$deps/asdcplib.tar.gz"
echo "dae875e676b0d82ed0bdf6105787c6e9f51344a1a0ac555849f7fd872261edc5  $deps/asdcplib.tar.gz" | sha256sum --check -
tar -xzf "$deps/asdcplib.tar.gz" -C "$deps/src" --strip-components=1
cmake -S "$deps/src" -B "$deps/build" -DCMAKE_BUILD_TYPE=Release -DWITHOUT_XML=ON
cmake --build "$deps/build" --target as-02-wrap -j 4
```

Fetch the tested Photon 5.0.1 runtime from Maven Central.

```bash
for artifact in \
  com.netflix.photon:Photon:5.0.1 \
  com.sandflow:regxmllib:1.2.0 \
  org.slf4j:slf4j-simple:2.1.0-alpha1 \
  org.slf4j:slf4j-api:2.1.0-alpha1 \
  org.glassfish.jaxb:jaxb-runtime:4.0.5 \
  org.glassfish.jaxb:jaxb-core:4.0.5 \
  org.glassfish.jaxb:txw2:4.0.5 \
  jakarta.xml.bind:jakarta.xml.bind-api:4.0.2 \
  jakarta.annotation:jakarta.annotation-api:3.0.0 \
  com.sun.istack:istack-commons-runtime:4.1.2 \
  jakarta.activation:jakarta.activation-api:2.1.3 \
  org.eclipse.angus:angus-activation:2.0.2
do
  IFS=: read -r group name version <<< "$artifact"
  file="$name-$version.jar"
  curl -fsSL "https://repo.maven.apache.org/maven2/${group//.//}/$name/$version/$file" -o "$deps/jars/$file"
done
export PATH="$deps/build/src:$PATH"
export CUTFORGE_PHOTON_CLASSPATH="$deps/jars/*"
```

Pin this host toolchain for repeatability. The general runtime fingerprint does not capture changes to optional Java jars or AS-02 binaries. Keep those two environment variables on the render host. JSON plans cannot set an executable or Java classpath. The optional integration test exercises a real authoring run.

```bash
python -m unittest discover -s tests -p test_imf.py -v
python tools/prove_imf.py /tmp/cutforge-proof-a
python tools/prove_imf.py /tmp/cutforge-proof-b
diff -rq /tmp/cutforge-proof-a/CutForge-IMF /tmp/cutforge-proof-b/CutForge-IMF
```

## Agent commands

Start with a compatible timeline and select the profile using the ordinary operation log.

```json
{"command":"edit","project":"base.json","out":"imf.json","operations":[{"op":"configure","values":{"delivery":{"preset":"imf"}}}]}
{"command":"submit","project":"imf.json","out":"Master_IMP"}
{"command":"qc","path":"Master_IMP.manifest.json"}
{"command":"imf_verify","path":"Master_IMP"}
```

The new output directory contains `ASSETMAP.xml`, one packing list, one composition playlist, `audio.mxf` and `video.mxf`. Keep the adjacent CutForge manifest outside the package. Verification checks the IDs, byte ranges, sizes, PKL and CPL hashes, track properties and durations. Photon IMPAnalyzer must return zero findings for all five files. A missing authoring tool or failing verification stops the export. Run `cutforge.imf.verify(path)` from Python to repeat the package check on a directory matching this exact supported profile. The proof script also decodes through the CPL using FFmpeg's IMF demuxer and demonstrates that a deliberate one-byte change in a temporary copy fails verification.

Independent analyzer results do not guarantee acceptance by a broadcaster or streaming service. Check the recipient's required application year, sound layout and delivery specification.
