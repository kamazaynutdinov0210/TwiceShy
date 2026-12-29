import React from 'react';
import { Composition, Still } from 'remotion';
import { Demo } from './Demo';
import { edit } from './lib';
import { Short, shortSeconds } from './Short';
import { Thumb } from './Thumb';

export const Root: React.FC = () => (
  <>
    <Composition id="Demo" component={Demo} width={1920} height={1080} fps={edit.fps} durationInFrames={Math.round(edit.seconds * edit.fps)} />
    <Composition id="Short" component={Short} width={1080} height={1920} fps={edit.fps} durationInFrames={Math.round(shortSeconds * edit.fps)} />
    <Still id="Thumbnail" component={Thumb} width={1280} height={720} />
  </>
);
