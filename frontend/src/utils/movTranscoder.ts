/**
 * Lazy on-demand browser transcoder (.MOV / ProRes / HEVC -> MP4 H.264)
 * using single-threaded @ffmpeg/ffmpeg + @ffmpeg/core (no SharedArrayBuffer / COOP-COEP needed).
 * Loaded dynamically only when the browser's <video> element cannot decode an uploaded file.
 */

let ffmpegInstance: any = null;
let ffmpegLoadPromise: Promise<any> | null = null;

async function getFfmpeg(onProgress?: (pct: number, stage: string) => void): Promise<any> {
  if (ffmpegInstance) return ffmpegInstance;
  if (ffmpegLoadPromise) return ffmpegLoadPromise;

  ffmpegLoadPromise = (async () => {
    onProgress?.(5, 'Cargando conversor MP4 (primera vez)...');
    const [{ FFmpeg }, { toBlobURL }] = await Promise.all([
      import('@ffmpeg/ffmpeg'),
      import('@ffmpeg/util'),
    ]);

    const ffmpeg = new FFmpeg();
    const baseURL = 'https://unpkg.com/@ffmpeg/core@0.12.6/dist/esm';
    await ffmpeg.load({
      coreURL: await toBlobURL(`${baseURL}/ffmpeg-core.js`, 'text/javascript'),
      wasmURL: await toBlobURL(`${baseURL}/ffmpeg-core.wasm`, 'application/wasm'),
    });

    ffmpegInstance = ffmpeg;
    return ffmpeg;
  })();

  try {
    return await ffmpegLoadPromise;
  } catch (err) {
    ffmpegLoadPromise = null;
    throw err;
  }
}

export async function transcodeVideoToMp4(
  file: File,
  onProgress?: (pct: number, stage: string) => void
): Promise<File> {
  const ffmpeg = await getFfmpeg(onProgress);
  const { fetchFile } = await import('@ffmpeg/util');

  const extMatch = file.name.match(/\.([a-zA-Z0-9]+)$/);
  const ext = extMatch ? extMatch[1].toLowerCase() : 'mov';
  const inputName = `input_src.${ext}`;
  const outputName = 'output_h264.mp4';

  const progressHandler = ({ progress }: { progress: number }) => {
    const pct = Math.max(10, Math.min(98, Math.round(10 + (progress || 0) * 88)));
    onProgress?.(pct, `Exportando a MP4 (${pct}%)...`);
  };

  ffmpeg.on('progress', progressHandler);

  try {
    onProgress?.(8, 'Leyendo vídeo original...');
    await ffmpeg.writeFile(inputName, await fetchFile(file));

    onProgress?.(12, 'Convirtiendo a MP4 (H.264)...');
    const exitCode = await ffmpeg.exec([
      '-i',
      inputName,
      '-c:v',
      'libx264',
      '-preset',
      'ultrafast',
      '-crf',
      '24',
      '-pix_fmt',
      'yuv420p',
      '-vf',
      "scale='min(720,iw)':-2",
      '-r',
      '30',
      '-an',
      '-movflags',
      '+faststart',
      outputName,
    ]);

    if (exitCode !== 0) {
      throw new Error(`FFmpeg finalizó con código ${exitCode}`);
    }

    const data = (await ffmpeg.readFile(outputName)) as Uint8Array;
    if (!data || data.byteLength < 1024) {
      throw new Error('El MP4 generado está vacío.');
    }

    const baseName = file.name.replace(/\.[^.]+$/, '') || 'video';
    const mp4Bytes = new Uint8Array(data.byteLength);
    mp4Bytes.set(data);
    const mp4File = new File([mp4Bytes], `${baseName}.mp4`, {
      type: 'video/mp4',
      lastModified: Date.now(),
    });

    onProgress?.(100, 'MP4 listo');
    return mp4File;
  } finally {
    try {
      ffmpeg.off('progress', progressHandler);
    } catch {
      // ignore listener detach failure
    }
    await ffmpeg.deleteFile(inputName).catch(() => {});
    await ffmpeg.deleteFile(outputName).catch(() => {});
  }
}
