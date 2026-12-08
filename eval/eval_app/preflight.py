"""Fast connectivity checks before a batch; compression failures remain fail-open."""
import socket
from urllib.parse import urlparse
from .client import session

def check(config):
    warnings = []
    proxy = urlparse(config['proxy_url'])
    try:
        with socket.create_connection((proxy.hostname, proxy.port or 80), timeout=2):
            pass
    except OSError as error:
        raise RuntimeError('Proxy unavailable; start eval/start_services.sh: ' + str(error)) from error
    local = urlparse(config['destination_url']).hostname in ('localhost','127.0.0.1','::1')
    with session() as client:
        if local:
            try:
                response = client.get(config['ollama_url']+'/api/tags', timeout=5)
                response.raise_for_status()
                installed = {m['name'] for m in response.json().get('models', [])}
                def available(name):
                    return name in installed or name+':latest' in installed
                if not available(config['model']):
                    raise RuntimeError(f"Destination model {config['model']} is not installed; use ollama pull {config['model']}")
                for model in config['judges']:
                    if not available(model):
                        warnings.append(f'Judge model {model} is not installed; its rating will be unavailable')
            except RuntimeError:
                raise
            except Exception as error:
                raise RuntimeError('Ollama unavailable: ' + str(error)) from error
        try:
            response = client.get(config['compressor_url']+'/health', timeout=5)
            response.raise_for_status()
        except Exception:
            warnings.append('Compressor unavailable; proxy should forward original requests unchanged')
    return warnings
