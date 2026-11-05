# Local manifest d9a2b908 has the exact production fe57f2fd config digest and
# identical 76 filesystem layers (read-only archive/RootFS verification).
FROM costflow-standard-directory-baseline:fe57-config
COPY business_api/api_project_directory_publication.py /app/business_api/api_project_directory_publication.py
RUN python -B -c "import hashlib,pathlib; p=pathlib.Path('/app/business_api/api_project_directory_publication.py'); b=p.read_bytes(); assert hashlib.sha256(b).hexdigest()=='b3d29e5a7d444145e7678ba01f008dee31638ad1dcc433562e6fa8c8c8b178b8'; compile(b,str(p),'exec')"
LABEL costflow.standard-directory.base-image="fe57f2fd8d27925573b23e472d28e7911130326145f41869f7cc1bc48fd6179b" costflow.standard-directory.module-sha256="b3d29e5a7d444145e7678ba01f008dee31638ad1dcc433562e6fa8c8c8b178b8"
