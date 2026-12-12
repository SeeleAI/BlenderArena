"""Native Harbor adapter: isolated offline verifier, then trusted-host PNG judge."""
from pathlib import Path
from harbor.models.verifier.result import VerifierResult
from harbor.verifier.verifier import Verifier,RewardFileNotFoundError
from .core import load,write
from .evaluate import visual


class ScanRepairVerifier(Verifier):
    async def verify(self):
        logs=self.trial_paths.verifier_dir
        try:
            try:
                await super().verify()
            except RewardFileNotFoundError:
                pass
            checked=await self.environment.exec(command='chmod -R a+rwX /logs/verifier',user='root',timeout_sec=30)
            if checked.return_code:raise RuntimeError('cannot_collect_offline_evidence')
            stage=logs/'scan_repair_v3'
            offline=load(stage/'OFFLINE_RESULT.json')
            result=offline if offline['status']=='submission_invalid' else await visual(stage)
            release=load(Path(__file__).resolve().parents[1]/'MANIFEST.json')['version']
            result['evaluator_version']=release
            write(logs/'evaluation.json',result)
            if result['status'] not in ('scored','submission_invalid') or result.get('score') is None:
                raise RuntimeError('scan_repair_v3_unresolved:'+result['status'])
            reward=float(result['score'])/100
            write(logs/'reward.json',{'reward':reward});(logs/'reward.txt').write_text(str(reward)+'\n')
            return VerifierResult(rewards={'reward':reward})
        except BaseException as exc:
            if not (logs/'evaluation.json').exists():
                write(logs/'evaluation.json',{'status':'evaluation_error','score':None,'error_type':type(exc).__name__,'reason':str(exc)})
            raise
