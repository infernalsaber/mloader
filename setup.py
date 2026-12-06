import os
from codecs import open

from setuptools import setup, find_packages

here = os.path.abspath(os.path.dirname(__file__))

package_name = "mloader"

about = {}
with open(
    os.path.join(here, package_name, "__version__.py"), "r", "utf-8"
) as f:
    exec(f.read(), about)

with open("README.md", "r", "utf-8") as f:
    readme = f.read()


setup(
    name=about["__title__"],
    version=about["__version__"],
    description=about["__description__"],
    long_description=readme,
    long_description_content_type="text/markdown",
    url=about["__url__"],
    packages=find_packages(),
    python_requires=">=3.10",
    install_requires=[
        "brotli==1.2.1",
        "certifi==2026.10.18",
        "cffi==2.1.1",
        "charset-normalizer==3.5.3",
        "click==8.5.1",
        "curl-adapter==1.2.3",
        "curl-cffi==0.16.3",
        "idna==3.15",
        "protobuf==7.36.2",
        "pycparser==3.11 ; python_full_version < '3.11' and implementation_name != 'PyPy'",
        "pycparser==3.12 ; python_full_version >= '3.11' and implementation_name != 'PyPy'",
        "pycurl==7.49.0",
        "requests==2.34.2",
        "urllib3==2.8.0",
    ],
    license=about["__license__"],
    zip_safe=False,
    classifiers=[
        "License :: OSI Approved :: GNU General Public License v3 (GPLv3)",
        "Programming Language :: Python",
        "Programming Language :: Python :: 3.10",
        "Programming Language :: Python :: 3.11",
        "Programming Language :: Python :: 3.12",
        "Programming Language :: Python :: 3.13",
        "Programming Language :: Python :: Implementation :: CPython",
    ],
    project_urls={"Source": about["__url__"]},
    entry_points={
        "console_scripts": [f"{about['__title__']} = mloader.__main__:main"]
    },
)
