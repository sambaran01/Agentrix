import { MyComposition } from "./Composition";
import { CinematicComposition } from "./Cinematic";

export const RemotionRoot: React.FC = () => {
  return (
    <>
      <MyComposition />
      <CinematicComposition />
    </>
  );
};
