import os from 'node:os';
import { Config } from '@remotion/cli/config';
import { chromiumPath } from './chromium.mjs';

Config.setBrowserExecutable(chromiumPath());
Config.setChromeMode('chrome-for-testing');
Config.setVideoImageFormat('jpeg');
Config.setJpegQuality(95);
Config.setCodec('h264');
Config.setCrf(17);
Config.setChromiumOpenGlRenderer('angle');  // draws on the graphics card, a little faster
Config.setPixelFormat('yuv420p');
Config.setColorSpace('bt709');  // without it the file is full-range yuvj420p, which some players show wrong
Config.setMuted(true);          // the sound is mixed by mix.mjs
// Memory, not cores, is the limit on a 16 GB computer. With 1 GB free, five pages at once gave damaged frames; verify.mjs looks for them.
Config.setConcurrency(Math.max(1, Math.min(5, Math.floor(os.freemem() / 1.2e9))));
Config.setOffthreadVideoCacheSizeInBytes(400 * 1024 * 1024);
Config.setDelayRenderTimeoutInMilliseconds(90_000);
Config.setOverwriteOutput(true);
